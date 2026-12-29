#!/usr/bin/env python3
"""Unit tests for hardware/onnx_op_audit.py using minimal synthetic ONNX protobuf payloads."""

from __future__ import annotations

import unittest

from hardware import onnx_op_audit as audit


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field_varint(field_num: int, value: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(value)


def _field_bytes(field_num: int, payload: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


def _build_node(op_type: str, domain: str = "") -> bytes:
    payload = _field_bytes(4, op_type.encode("utf-8"))
    if domain:
        payload += _field_bytes(7, domain.encode("utf-8"))
    return payload


def _build_value_info(name: str, elem_type: int, dims: list[int | str]) -> bytes:
    shape_payload = b""
    for d in dims:
        if isinstance(d, int):
            dim_msg = _field_varint(1, d)
        else:
            dim_msg = _field_bytes(2, d.encode("utf-8"))
        shape_payload += _field_bytes(1, dim_msg)
    tensor_type = _field_varint(1, elem_type) + _field_bytes(2, shape_payload)
    type_proto = _field_bytes(1, tensor_type)
    return _field_bytes(1, name.encode("utf-8")) + _field_bytes(2, type_proto)


def _build_initializer(dtype_id: int) -> bytes:
    return _field_varint(2, dtype_id)


def _build_model(
    *,
    opset: int,
    ops: list[str],
    init_dtypes: list[int],
    inputs: list[tuple[str, int, list[int | str]]],
) -> bytes:
    graph = b""
    for op in ops:
        graph += _field_bytes(1, _build_node(op))
    for dt in init_dtypes:
        graph += _field_bytes(5, _build_initializer(dt))
    for name, dt, dims in inputs:
        graph += _field_bytes(11, _build_value_info(name, dt, dims))
    opset_import = _field_bytes(1, b"") + _field_varint(2, opset)
    return _field_varint(1, 9) + _field_bytes(7, graph) + _field_bytes(8, opset_import)


class TestOnnxOpAudit(unittest.TestCase):
    def test_static_qdq_int8_graph_is_clean(self) -> None:
        raw = _build_model(
            opset=17,
            ops=["QuantizeLinear", "Conv", "DequantizeLinear", "Add"],
            init_dtypes=[1, 3],  # FLOAT, INT8
            inputs=[("audio", 1, [1, 128, 300])],
        )
        parsed = audit.parse_onnx_bytes(raw)
        compat = audit.evaluate_ryzen_ai_vitisai_compatibility(parsed)
        self.assertTrue(compat["clean_vitisai_compatible"])
        self.assertFalse(compat["has_fp16_tensors"])
        self.assertFalse(compat["has_dynamic_quant_ops"])
        self.assertEqual(compat["unsupported_in_all_modes"], {})
        self.assertEqual(compat["dynamic_input_count"], 0)

    def test_dynamic_quant_cohere_like_graph_flagged(self) -> None:
        raw = _build_model(
            opset=20,
            ops=["DynamicQuantizeLinear", "MatMulInteger", "MatMulInteger", "IsNaN", "Conv"],
            init_dtypes=[1, 2],  # FLOAT, UINT8
            inputs=[("input_features", 1, ["batch", 128, "frames"])],
        )
        parsed = audit.parse_onnx_bytes(raw)
        compat = audit.evaluate_ryzen_ai_vitisai_compatibility(parsed)
        self.assertFalse(compat["clean_vitisai_compatible"])
        self.assertTrue(compat["has_dynamic_quant_ops"])
        self.assertEqual(compat["dynamic_input_count"], 1)
        self.assertEqual(
            compat["unsupported_in_all_modes"],
            {"DynamicQuantizeLinear": 1, "MatMulInteger": 2, "IsNaN": 1},
        )

    def test_fp16_graph_flagged_for_xdna2(self) -> None:
        raw = _build_model(
            opset=20,
            ops=["Conv", "MatMul", "Softmax", "LogSoftmax"],
            init_dtypes=[10],  # FLOAT16
            inputs=[("input_features", 10, ["batch", 128, "frames"])],
        )
        parsed = audit.parse_onnx_bytes(raw)
        compat = audit.evaluate_ryzen_ai_vitisai_compatibility(parsed)
        self.assertFalse(compat["clean_vitisai_compatible"])
        self.assertTrue(compat["has_fp16_tensors"])
        self.assertEqual(compat["unsupported_in_all_modes"], {"LogSoftmax": 1})


if __name__ == "__main__":
    unittest.main()
