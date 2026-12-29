#!/usr/bin/env python3
"""Pure-stdlib ONNX protobuf operator & precision auditor for AMD Ryzen AI VitisAI EP.

Reads `.onnx` model headers and graph nodes directly via the protobuf wire format
(no `onnx` or `onnxruntime` package required) and checks:
  1. Opset versions, graph inputs/outputs, and dynamic symbolic dimensions.
  2. Tensor element data types (detecting FP16 models, which AMD XDNA2 VitisAI EP
     does not natively execute; Ryzen AI 1.9.0 supports BF16, A16W8, A8W8, XINT8).
  3. Operator histogram compared against the documented AMD Ryzen AI Software 1.9.0
     Supported Operators matrix (`https://ryzenai.docs.amd.com/en/main/ops_support.html`).

This tool is 100% read-only, offline, non-root, and imposes zero GPU load.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import struct
import sys
from pathlib import Path
from typing import Any

# ONNX TensorProto.DataType enum values (onnx.proto3)
ONNX_DATA_TYPES: dict[int, str] = {
    0: "UNDEFINED",
    1: "FLOAT",
    2: "UINT8",
    3: "INT8",
    4: "UINT16",
    5: "INT16",
    6: "INT32",
    7: "INT64",
    8: "STRING",
    9: "BOOL",
    10: "FLOAT16",
    11: "DOUBLE",
    12: "UINT32",
    13: "UINT64",
    14: "COMPLEX64",
    15: "COMPLEX128",
    16: "BFLOAT16",
}

# Verified directly from AMD Ryzen AI Software 1.9.0 Supported Operators table:
# https://ryzenai.docs.amd.com/en/main/ops_support.html (page published 2026-12-09).
RYZEN_AI_1_9_OPS: dict[str, frozenset[str]] = {
    "BF16": frozenset(
        {
            "Abs", "Add", "And", "ArgMax", "ArgMin", "AveragePool",
            "BatchNormalization", "BitShift", "BitwiseAnd", "BitwiseNot",
            "BitwiseOr", "BitwiseXor", "Cast", "Ceil", "Clip", "Concat",
            "Constant", "ConstantOfShape", "Conv", "ConvTranspose", "CumSum",
            "DepthToSpace", "Div", "Einsum", "Equal", "Erf", "Exp", "Expand",
            "Flatten", "Floor", "Gather", "GatherElements", "Gemm",
            "GlobalAveragePool", "Greater", "GreaterOrEqual", "GridSample",
            "GroupConv", "Identity", "InstanceNormalization", "LSTM",
            "Less", "LessOrEqual", "Log", "MatMul", "Max", "MaxPool", "Min",
            "Mod", "Mul", "Neg", "Not", "Or", "Pad", "Pow", "Range",
            "Reciprocal", "ReduceMax", "ReduceMean", "ReduceMin", "ReduceSum",
            "Reshape", "Resize", "Round", "STFT", "ScatterND", "Shape",
            "Shrink", "Sign", "Size", "Slice", "Softsign", "Split", "Sqrt",
            "Squeeze", "Sub", "Tanh", "ThresholdedRelu", "Tile", "TopK",
            "Transpose", "Unsqueeze", "Upsample", "Where", "Xor",
        }
    ),
    "A16W8": frozenset(
        {
            "Add", "AveragePool", "BatchNormalization", "Clip", "Concat",
            "Constant", "ConstantOfShape", "Conv", "ConvTranspose", "Cos",
            "DepthToSpace", "DequantizeLinear", "Div", "Elu", "Exp", "Expand",
            "Flatten", "GatherElements", "Gelu", "Gemm", "GlobalAveragePool",
            "GlobalMaxPool", "GroupNormalization", "Identity",
            "InstanceNormalization", "LeakyRelu", "MatMul", "Max", "MaxPool",
            "Min", "Mul", "Pad", "Pow", "QLinearConv", "QuantizeLinear",
            "Reciprocal", "ReduceMax", "ReduceMin", "Relu", "Reshape",
            "Sigmoid", "Sin", "Slice", "Softmax", "Split", "Sqrt", "Squeeze",
            "Sub", "Tanh", "TopK", "Transpose", "Unsqueeze", "Upsample",
            "Where",
        }
    ),
    "A8W8": frozenset(
        {
            "Add", "AveragePool", "BatchNormalization", "Clip", "Concat",
            "Constant", "ConstantOfShape", "Conv", "ConvTranspose", "Cos",
            "DepthToSpace", "DequantizeLinear", "Div", "Expand", "Flatten",
            "Gelu", "Gemm", "GlobalAveragePool", "GlobalMaxPool",
            "GroupNormalization", "HardSigmoid", "HardSwish", "Identity",
            "InstanceNormalization", "LeakyRelu", "MatMul", "Max", "MaxPool",
            "Min", "Mul", "Pad", "Pow", "QLinearConv", "QLinearMatMul",
            "QuantizeLinear", "Reciprocal", "ReduceMax", "ReduceMean",
            "ReduceMin", "ReduceSum", "Relu", "Reshape", "Resize", "Sigmoid",
            "Sin", "Slice", "Softmax", "Sqrt", "Squeeze", "Sub", "Transpose",
            "Unsqueeze", "Upsample",
        }
    ),
    "XINT8": frozenset(
        {
            "Abs", "Add", "And", "ArgMax", "ArgMin", "AveragePool",
            "BatchNormalization", "BitShift", "BitwiseAnd", "BitwiseNot",
            "BitwiseOr", "BitwiseXor", "Cast", "Ceil", "Celu", "Clip",
            "Concat", "Constant", "ConstantOfShape", "Conv", "CumSum",
            "DepthToSpace", "DequantizeLinear", "Div", "Elu", "Equal", "Erf",
            "Expand", "Flatten", "Floor", "Gelu", "Gemm", "GlobalAveragePool",
            "GlobalMaxPool", "Greater", "GreaterOrEqual", "GroupNormalization",
            "HardSwish", "Identity", "InstanceNormalization",
            "LayerNormalization", "LeakyRelu", "Less", "LessOrEqual", "Log",
            "MatMul", "Max", "MaxPool", "Min", "Mish", "Mul", "Neg", "Or",
            "Pad", "Pow", "Range", "Reciprocal", "ReduceMax", "ReduceMean",
            "ReduceMin", "ReduceSum", "Relu", "Reshape", "Resize", "Round",
            "STFT", "Shape", "Shrink", "Sign", "Slice", "Softmax", "Softsign",
            "Sqrt", "Squeeze", "Sub", "Tanh", "ThresholdedRelu", "Tile",
            "TopK", "Transpose", "Unsqueeze", "Upsample", "Where",
        }
    ),
}

RYZEN_AI_1_9_ANY_OP: frozenset[str] = frozenset().union(*RYZEN_AI_1_9_OPS.values())


def _redact_home(path_text: str) -> str:
    home = os.path.expanduser("~")
    if home and home != "/" and path_text.startswith(home):
        return "~" + path_text[len(home) :]
    return path_text


def _read_varint(buf: memoryview, pos: int, end: int) -> tuple[int, int]:
    shift = 0
    val = 0
    while pos < end:
        byte = buf[pos]
        pos += 1
        val |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return val, pos
        shift += 7
        if shift > 70:
            raise ValueError("Invalid protobuf varint")
    raise ValueError("Truncated protobuf varint")


def _skip_field(buf: memoryview, pos: int, end: int, wire_type: int) -> int:
    if wire_type == 0:
        _, pos = _read_varint(buf, pos, end)
        return pos
    if wire_type == 1:
        return pos + 8
    if wire_type == 2:
        length, pos = _read_varint(buf, pos, end)
        return pos + length
    if wire_type == 5:
        return pos + 4
    raise ValueError(f"Unsupported protobuf wire type: {wire_type}")


def _parse_tensor_shape_proto(buf: memoryview, start: int, end: int) -> list[int | str]:
    dims: list[int | str] = []
    pos = start
    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 7
        if field_num == 1 and wire_type == 2:  # Dimension dim
            length, pos = _read_varint(buf, pos, end)
            d_end = pos + length
            dim_val: int | str = "?"
            d_pos = pos
            while d_pos < d_end:
                d_tag, d_pos = _read_varint(buf, d_pos, d_end)
                d_fn = d_tag >> 3
                d_wt = d_tag & 7
                if d_fn == 1 and d_wt == 0:  # dim_value (int64)
                    dim_val, d_pos = _read_varint(buf, d_pos, d_end)
                elif d_fn == 2 and d_wt == 2:  # dim_param (string)
                    slen, d_pos = _read_varint(buf, d_pos, d_end)
                    dim_val = bytes(buf[d_pos : d_pos + slen]).decode("utf-8", "replace")
                    d_pos += slen
                else:
                    d_pos = _skip_field(buf, d_pos, d_end, d_wt)
            dims.append(dim_val)
            pos = d_end
        else:
            pos = _skip_field(buf, pos, end, wire_type)
    return dims


def _parse_value_info_proto(buf: memoryview, start: int, end: int) -> dict[str, Any]:
    name = ""
    elem_type = 0
    shape: list[int | str] = []
    pos = start
    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 7
        if field_num == 1 and wire_type == 2:  # name
            slen, pos = _read_varint(buf, pos, end)
            name = bytes(buf[pos : pos + slen]).decode("utf-8", "replace")
            pos += slen
        elif field_num == 2 and wire_type == 2:  # TypeProto type
            tlen, pos = _read_varint(buf, pos, end)
            t_end = pos + tlen
            t_pos = pos
            while t_pos < t_end:
                t_tag, t_pos = _read_varint(buf, t_pos, t_end)
                t_fn = t_tag >> 3
                t_wt = t_tag & 7
                if t_fn == 1 and t_wt == 2:  # TypeProto.Tensor tensor_type
                    ttlen, t_pos = _read_varint(buf, t_pos, t_end)
                    tt_end = t_pos + ttlen
                    tt_pos = t_pos
                    while tt_pos < tt_end:
                        tt_tag, tt_pos = _read_varint(buf, tt_pos, tt_end)
                        tt_fn = tt_tag >> 3
                        tt_wt = tt_tag & 7
                        if tt_fn == 1 and tt_wt == 0:  # elem_type
                            elem_type, tt_pos = _read_varint(buf, tt_pos, tt_end)
                        elif tt_fn == 2 and tt_wt == 2:  # shape
                            shlen, tt_pos = _read_varint(buf, tt_pos, tt_end)
                            shape = _parse_tensor_shape_proto(buf, tt_pos, tt_pos + shlen)
                            tt_pos += shlen
                        else:
                            tt_pos = _skip_field(buf, tt_pos, tt_end, tt_wt)
                    t_pos = tt_end
                else:
                    t_pos = _skip_field(buf, t_pos, t_end, t_wt)
            pos = t_end
        else:
            pos = _skip_field(buf, pos, end, wire_type)
    return {
        "name": name,
        "dtype": ONNX_DATA_TYPES.get(elem_type, f"UNKNOWN({elem_type})"),
        "shape": shape,
    }


def _parse_tensor_dtype(buf: memoryview, start: int, end: int) -> str:
    pos = start
    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 7
        if field_num == 2 and wire_type == 0:  # TensorProto.data_type
            dtype_id, pos = _read_varint(buf, pos, end)
            return ONNX_DATA_TYPES.get(dtype_id, f"UNKNOWN({dtype_id})")
        pos = _skip_field(buf, pos, end, wire_type)
    return "UNDEFINED"


def _parse_node_op_type(buf: memoryview, start: int, end: int) -> tuple[str, str]:
    op_type = ""
    domain = ""
    pos = start
    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 7
        if field_num == 4 and wire_type == 2:  # NodeProto.op_type
            slen, pos = _read_varint(buf, pos, end)
            op_type = bytes(buf[pos : pos + slen]).decode("utf-8", "replace")
            pos += slen
        elif field_num == 7 and wire_type == 2:  # NodeProto.domain
            slen, pos = _read_varint(buf, pos, end)
            domain = bytes(buf[pos : pos + slen]).decode("utf-8", "replace")
            pos += slen
        else:
            pos = _skip_field(buf, pos, end, wire_type)
    return op_type, domain


def _parse_opset_import(buf: memoryview, start: int, end: int) -> tuple[str, int]:
    domain = ""
    version = 0
    pos = start
    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 7
        if field_num == 1 and wire_type == 2:
            slen, pos = _read_varint(buf, pos, end)
            domain = bytes(buf[pos : pos + slen]).decode("utf-8", "replace")
            pos += slen
        elif field_num == 2 and wire_type == 0:
            version, pos = _read_varint(buf, pos, end)
        else:
            pos = _skip_field(buf, pos, end, wire_type)
    return domain, version


def parse_onnx_bytes(raw: bytes) -> dict[str, Any]:
    """Parse an ONNX ModelProto bytes payload into opset, dtypes, shapes, and op histogram."""
    buf = memoryview(raw)
    end = len(buf)
    pos = 0
    ir_version = 0
    opsets: list[dict[str, Any]] = []
    op_counts: collections.Counter[str] = collections.Counter()
    custom_domain_ops: collections.Counter[str] = collections.Counter()
    initializer_dtypes: collections.Counter[str] = collections.Counter()
    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []

    while pos < end:
        tag, pos = _read_varint(buf, pos, end)
        field_num = tag >> 3
        wire_type = tag & 7
        if field_num == 1 and wire_type == 0:  # ir_version
            ir_version, pos = _read_varint(buf, pos, end)
        elif field_num == 8 and wire_type == 2:  # opset_import
            olen, pos = _read_varint(buf, pos, end)
            dom, ver = _parse_opset_import(buf, pos, pos + olen)
            opsets.append({"domain": dom or "ai.onnx", "version": ver})
            pos += olen
        elif field_num == 7 and wire_type == 2:  # GraphProto graph
            glen, pos = _read_varint(buf, pos, end)
            g_end = pos + glen
            g_pos = pos
            while g_pos < g_end:
                g_tag, g_pos = _read_varint(buf, g_pos, g_end)
                g_fn = g_tag >> 3
                g_wt = g_tag & 7
                if g_fn == 1 and g_wt == 2:  # repeated NodeProto node
                    nlen, g_pos = _read_varint(buf, g_pos, g_end)
                    op_type, domain = _parse_node_op_type(buf, g_pos, g_pos + nlen)
                    if op_type:
                        op_counts[op_type] += 1
                        if domain and domain != "ai.onnx":
                            custom_domain_ops[f"{domain}:{op_type}"] += 1
                    g_pos += nlen
                elif g_fn == 5 and g_wt == 2:  # repeated TensorProto initializer
                    tlen, g_pos = _read_varint(buf, g_pos, g_end)
                    dtype = _parse_tensor_dtype(buf, g_pos, g_pos + tlen)
                    initializer_dtypes[dtype] += 1
                    g_pos += tlen
                elif g_fn == 11 and g_wt == 2:  # repeated ValueInfoProto input
                    vlen, g_pos = _read_varint(buf, g_pos, g_end)
                    inputs.append(_parse_value_info_proto(buf, g_pos, g_pos + vlen))
                    g_pos += vlen
                elif g_fn == 12 and g_wt == 2:  # repeated ValueInfoProto output
                    vlen, g_pos = _read_varint(buf, g_pos, g_end)
                    outputs.append(_parse_value_info_proto(buf, g_pos, g_pos + vlen))
                    g_pos += vlen
                else:
                    g_pos = _skip_field(buf, g_pos, g_end, g_wt)
            pos = g_end
        else:
            pos = _skip_field(buf, pos, end, wire_type)

    return {
        "ir_version": ir_version,
        "opsets": opsets,
        "total_nodes": sum(op_counts.values()),
        "unique_ops": len(op_counts),
        "op_counts": dict(op_counts.most_common()),
        "custom_domain_ops": dict(custom_domain_ops.most_common()),
        "initializer_dtypes": dict(initializer_dtypes.most_common()),
        "inputs": inputs,
        "outputs": outputs,
    }


def evaluate_ryzen_ai_vitisai_compatibility(parsed: dict[str, Any]) -> dict[str, Any]:
    """Compare parsed ONNX graph properties against AMD Ryzen AI 1.9.0 VitisAI EP support."""
    op_counts: dict[str, int] = parsed.get("op_counts", {})
    init_dtypes: dict[str, int] = parsed.get("initializer_dtypes", {})
    inputs: list[dict[str, Any]] = parsed.get("inputs", [])

    unsupported_everywhere = {
        op: cnt for op, cnt in op_counts.items() if op not in RYZEN_AI_1_9_ANY_OP
    }
    unsupported_by_mode: dict[str, dict[str, int]] = {}
    for mode, supported_ops in RYZEN_AI_1_9_OPS.items():
        unsupported_by_mode[mode] = {
            op: cnt for op, cnt in op_counts.items() if op not in supported_ops
        }

    dynamic_inputs = [
        {"name": inp["name"], "shape": inp["shape"]}
        for inp in inputs
        if any(isinstance(dim, str) for dim in inp.get("shape", []))
    ]

    has_fp16_weights_or_io = (
        init_dtypes.get("FLOAT16", 0) > 0
        or any(inp.get("dtype") == "FLOAT16" for inp in inputs)
    )
    has_dynamic_quant_ops = (
        op_counts.get("DynamicQuantizeLinear", 0) > 0
        or op_counts.get("MatMulInteger", 0) > 0
    )

    incompatibilities: list[str] = []
    if has_fp16_weights_or_io:
        incompatibilities.append(
            "Model contains FLOAT16 tensors/inputs; AMD Ryzen AI 1.9.0 VitisAI EP supports "
            "BF16 (compiled from FP32), A16W8, A8W8, and XINT8, not native FP16 execution."
        )
    if has_dynamic_quant_ops:
        incompatibilities.append(
            "Model uses dynamic integer quantization ops "
            f"(DynamicQuantizeLinear={op_counts.get('DynamicQuantizeLinear', 0)}, "
            f"MatMulInteger={op_counts.get('MatMulInteger', 0)}) which are absent from the "
            "Ryzen AI 1.9.0 VitisAI EP supported operator matrix (requires static QDQ "
            "QuantizeLinear/DequantizeLinear or Quark calibration)."
        )
    if unsupported_everywhere:
        ops_summary = ", ".join(
            f"{op}({cnt})" for op, cnt in sorted(unsupported_everywhere.items())
        )
        incompatibilities.append(
            f"Contains ops absent from all Ryzen AI 1.9.0 VitisAI EP precision modes: {ops_summary}."
        )
    if dynamic_inputs:
        incompatibilities.append(
            f"Graph has {len(dynamic_inputs)} dynamic symbolic input shape(s); VitisAI EP "
            "XDNA2 compilation requires fixed/bucketed shapes or CPU fallback for dynamic graphs."
        )

    return {
        "clean_vitisai_compatible": len(incompatibilities) == 0,
        "has_fp16_tensors": has_fp16_weights_or_io,
        "has_dynamic_quant_ops": has_dynamic_quant_ops,
        "dynamic_input_count": len(dynamic_inputs),
        "dynamic_inputs": dynamic_inputs,
        "unsupported_in_all_modes": unsupported_everywhere,
        "unsupported_node_count_by_mode": {
            mode: sum(missing.values()) for mode, missing in unsupported_by_mode.items()
        },
        "unsupported_ops_by_mode": unsupported_by_mode,
        "incompatibilities": incompatibilities,
    }


def audit_onnx_file(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    parsed = parse_onnx_bytes(raw)
    compat = evaluate_ryzen_ai_vitisai_compatibility(parsed)
    return {
        "file": _redact_home(str(path)),
        "size_mb": round(len(raw) / (1024 * 1024), 2),
        "graph": parsed,
        "ryzen_ai_1_9_vitisai_audit": compat,
    }


def format_human(results: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        "Inkwisp ONNX -> AMD Ryzen AI 1.9.0 VitisAI EP Compatibility Audit",
        "=================================================================",
    ]
    for item in results:
        g = item["graph"]
        c = item["ryzen_ai_1_9_vitisai_audit"]
        opset_str = ", ".join(f"{o['domain']}@{o['version']}" for o in g["opsets"])
        lines.append(f"Model : {item['file']} ({item['size_mb']} MiB)")
        lines.append(
            f"  IR={g['ir_version']} | opsets=[{opset_str}] | nodes={g['total_nodes']} "
            f"| unique_ops={g['unique_ops']}"
        )
        lines.append(f"  Init dtypes : {g['initializer_dtypes']}")
        for inp in g["inputs"]:
            lines.append(f"  Input       : {inp['name']} {inp['dtype']} {inp['shape']}")
        lines.append(
            f"  VitisAI EP  : clean_compatible={c['clean_vitisai_compatible']} "
            f"| fp16={c['has_fp16_tensors']} | dynamic_quant={c['has_dynamic_quant_ops']}"
        )
        lines.append(
            f"  Unsupported nodes by mode : {c['unsupported_node_count_by_mode']}"
        )
        if c["unsupported_in_all_modes"]:
            lines.append(
                f"  Absent from ALL modes     : {c['unsupported_in_all_modes']}"
            )
        for reason in c["incompatibilities"]:
            lines.append(f"  - {reason}")
        lines.append("-" * 65)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only pure-stdlib ONNX operator audit vs AMD Ryzen AI 1.9.0 VitisAI EP."
    )
    parser.add_argument(
        "paths",
        nargs="+",
        help="One or more .onnx files or directories containing .onnx files.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args(argv)

    files: list[Path] = []
    for raw_p in args.paths:
        p = Path(os.path.expanduser(raw_p))
        if p.is_dir():
            files.extend(sorted(p.glob("*.onnx")))
        elif p.is_file():
            files.append(p)
        else:
            print(f"Path not found: {raw_p}", file=sys.stderr)
            return 2

    if not files:
        print("No .onnx files found.", file=sys.stderr)
        return 2

    results = [audit_onnx_file(f) for f in files]
    if args.json:
        print(json.dumps(results, indent=2, sort_keys=True))
    else:
        print(format_human(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
