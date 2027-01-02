//! Personal spellings live outside the ASR engines. Match original text once,
//! at Unicode word boundaries, with the longest matching phrase taking priority.
use crate::privacy::{sanitize_transcript, SensitiveText};
use serde::{Deserialize, Serialize};
use std::{collections::HashMap, fmt, sync::Arc};
use unicode_segmentation::UnicodeSegmentation;

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rule {
    pub spoken: String,
    pub written: String,
}

#[derive(Default)]
struct Node {
    children: HashMap<String, Node>,
    end: Option<usize>,
}

#[derive(Clone, Default, Serialize, Deserialize)]
#[serde(try_from = "Vec<Rule>", into = "Vec<Rule>")]
pub struct Vocabulary {
    rules: Arc<Vec<Rule>>,
    root: Arc<Node>,
}

impl fmt::Debug for Vocabulary {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Vocabulary({} rules)", self.rules.len())
    }
}

impl From<Vocabulary> for Vec<Rule> {
    fn from(v: Vocabulary) -> Self {
        Arc::unwrap_or_clone(v.rules)
    }
}

fn key(s: &str) -> String {
    if s.trim().is_empty() {
        " ".to_owned()
    } else {
        s.to_lowercase()
    }
}

impl TryFrom<Vec<Rule>> for Vocabulary {
    type Error = &'static str;
    fn try_from(mut rules: Vec<Rule>) -> Result<Self, Self::Error> {
        if rules.len() > 512 {
            return Err("At most 512 spelling rules");
        }
        let mut root = Node::default();
        for (i, rule) in rules.iter_mut().enumerate() {
            for text in [&mut rule.spoken, &mut rule.written] {
                if text.trim().is_empty()
                    || text.chars().count() > 120
                    || text
                        .chars()
                        .any(|c| c.is_control() || matches!(c, '\u{2028}' | '\u{2029}'))
                {
                    return Err("Use 1 to 120 characters and no line breaks per phrase");
                }
                *text = text.trim().to_owned();
            }
            if !rule.spoken.chars().any(char::is_alphanumeric) {
                return Err("A spoken phrase needs at least one letter or digit");
            }
            let mut node = &mut root;
            for part in rule.spoken.split_word_bounds() {
                node = node.children.entry(key(part)).or_default();
            }
            if node.end.replace(i).is_some() {
                return Err("Duplicate spoken phrase");
            }
        }
        Ok(Self {
            rules: Arc::new(rules),
            root: Arc::new(root),
        })
    }
}

impl Vocabulary {
    pub fn apply(&self, input: SensitiveText) -> SensitiveText {
        if self.rules.is_empty() || input.is_empty() {
            return input;
        }
        let text = input.expose();
        let chunks: Vec<_> = text
            .split_word_bound_indices()
            .map(|(idx, part)| (idx, key(part)))
            .collect();
        let mut result = zeroize::Zeroizing::new(String::with_capacity(text.len()));
        let mut i = 0;
        while i < chunks.len() {
            let mut node = self.root.as_ref();
            let mut best = None;
            for (j, (_, token)) in chunks.iter().enumerate().skip(i) {
                let Some(next) = node.children.get(token) else {
                    break;
                };
                node = next;
                if let Some(rule) = node.end {
                    best = Some((j + 1, rule));
                }
            }
            if let Some((next, rule)) = best {
                result.push_str(&self.rules[rule].written);
                i = next;
            } else {
                let end = chunks.get(i + 1).map_or(text.len(), |c| c.0);
                result.push_str(&text[chunks[i].0..end]);
                i += 1;
            }
            // Never let a short expansion rule turn input into an unbounded payload.
            if result.len() > text.len().max(48 * 1024) {
                return input;
            }
        }
        sanitize_transcript(&result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn rule(spoken: &str, written: &str) -> Rule {
        Rule {
            spoken: spoken.into(),
            written: written.into(),
        }
    }

    #[test]
    fn whole_words_longest_first_non_recursive_and_literal() {
        let dict = Vocabulary::try_from(vec![
            rule("ink", "ink!"),
            rule("ink wisp", "Inkwisp"),
            rule("Inkwisp", "other"),
            rule("sea plus plus", "C++"),
            rule("my value", "$1"),
        ])
        .unwrap();
        let input = SensitiveText::new("INK wisp, pink ink. Sea plus plus: my value".into());
        assert_eq!(dict.apply(input).expose(), "Inkwisp, pink ink!. C++: $1");
        assert!(!format!("{dict:?}").contains("Inkwisp"));
    }

    #[test]
    fn handles_indic_scripts_and_preserves_unmatched_punctuation() {
        let dict = Vocabulary::try_from(vec![rule("హైదరాబాద్", "Hyderabad"), rule("नमस्ते", "Namaste")])
            .unwrap();
        let input = SensitiveText::new("నేటి హైదరాబాద్. నమస్కారం! नमस्ते।".into());
        assert_eq!(dict.apply(input).expose(), "నేటి Hyderabad. నమస్కారం! Namaste।");
    }

    #[test]
    fn rejects_ambiguous_and_unsafe_mappings() {
        for rules in [
            vec![rule("Git", "A"), rule("git", "B")],
            vec![rule("x", "echo\n")],
            vec![rule("a", "\x1b[H")],
            vec![rule("  ", "oops")],
        ] {
            assert!(Vocabulary::try_from(rules).is_err());
        }
    }
}
