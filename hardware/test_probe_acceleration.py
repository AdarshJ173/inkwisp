#!/usr/bin/env python3
"""Unit and live read-only smoke tests for hardware/probe_acceleration.py."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

HARDWARE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(HARDWARE_DIR))

import probe_acceleration as pa  # noqa: E402


class TestEvaluateNpuReadiness(unittest.TestCase):
    """Ensure kernel node presence alone NEVER produces a misleading 'ready' verdict."""

    def _base_sysfs(self, device_id: str = "0x17f0") -> dict:
        return {
            "device_node": "/dev/accel/accel0",
            "device_node_exists": True,
            "vendor_id": "0x1022",
            "device_id": device_id,
            "revision": "0x10",
            "family": "Strix/Krackan",
            "generation": "XDNA2",
            "arch": "aie2p",
            "driver": "amdxdna",
            "vbnv": "NPU Strix",
            "fw_version_sysfs": "1.1.2.64",
            "power_state": "D3hot",
            "firmware_files_present": 10,
        }

    def _base_uapi(self) -> dict:
        return {
            "node_opened": True,
            "firmware_version": "1.1.2.64",
            "aie_version": "1.1",
            "aie_metadata": {"cols": 8, "rows": 6},
            "errors": {},
        }

    def _memlock_ok(self) -> dict:
        return {
            "soft_bytes": None,
            "hard_bytes": None,
            "soft_unlimited": True,
            "hard_unlimited": True,
            "meets_min_instruction_bo_64mib": True,
            "meets_recommended_asr_2gib": True,
            "can_raise_non_root_to_64mib": True,
        }

    def _memlock_8mib(self) -> dict:
        return {
            "soft_bytes": 8 * 1024 * 1024,
            "hard_bytes": 8 * 1024 * 1024,
            "soft_unlimited": False,
            "hard_unlimited": False,
            "meets_min_instruction_bo_64mib": False,
            "meets_recommended_asr_2gib": False,
            "can_raise_non_root_to_64mib": False,
        }

    def _xrt_missing(self) -> dict:
        return {
            "xrt_smi_path": None,
            "libxrt_coreutil": None,
            "libxrt_driver_xdna": None,
            "plugin_undefined_symbols": [],
            "xrt_examine_devices_found": None,
            "xrt_examine_error": None,
            "fastflowlm_path": None,
            "fastflowlm_version": None,
        }

    def _xrt_ready_with_flm(self) -> dict:
        return {
            "xrt_smi_path": "/usr/bin/xrt-smi",
            "libxrt_coreutil": "/usr/lib/libxrt_coreutil.so.2",
            "libxrt_driver_xdna": "/usr/lib/libxrt_driver_xdna.so.2",
            "plugin_undefined_symbols": [],
            "xrt_examine_devices_found": 1,
            "xrt_examine_error": None,
            "fastflowlm_path": "/usr/bin/flm",
            "fastflowlm_version": "FLM v1.0.17",
        }

    def _ort_cpu_only(self) -> dict:
        return {
            "installed": True,
            "ort_version": "1.32.0",
            "providers": ["AzureExecutionProvider", "CPUExecutionProvider"],
        }

    def test_kernel_node_alone_is_blocked_not_enabled(self) -> None:
        res = pa.evaluate_npu_readiness(
            accel_exists=True,
            sysfs_info=self._base_sysfs(),
            uapi_info=self._base_uapi(),
            memlock=self._memlock_8mib(),
            xrt=self._xrt_missing(),
            ort=self._ort_cpu_only(),
        )
        self.assertTrue(res["kernel_ready"])
        self.assertFalse(res["usable_for_asr"])
        self.assertEqual(res["status"], "kernel_only_blocked")
        joined = "\n".join(res["blockers"])
        self.assertIn("RLIMIT_MEMLOCK", joined)
        self.assertIn("XRT", joined)
        self.assertIn("VitisAIExecutionProvider", joined)

    def test_xrt_plugin_abi_mismatch_blocks_npu(self) -> None:
        broken_xrt = self._xrt_ready_with_flm()
        broken_xrt["plugin_undefined_symbols"] = [
            "undefined symbol: _ZN8xrt_core7elf_int18get_partition_sizeERKN3xrt3elfE"
        ]
        broken_xrt["xrt_examine_devices_found"] = 0
        res = pa.evaluate_npu_readiness(
            accel_exists=True,
            sysfs_info=self._base_sysfs(),
            uapi_info=self._base_uapi(),
            memlock=self._memlock_ok(),
            xrt=broken_xrt,
            ort=self._ort_cpu_only(),
        )
        self.assertFalse(res["xrt_ready"])
        self.assertFalse(res["usable_for_asr"])
        self.assertTrue(any("ABI mismatch" in b for b in res["blockers"]))

    def test_xdna1_phoenix_blocked_for_xdna2_asr_stack(self) -> None:
        res = pa.evaluate_npu_readiness(
            accel_exists=True,
            sysfs_info=self._base_sysfs(device_id="0x1502"),
            uapi_info=self._base_uapi(),
            memlock=self._memlock_ok(),
            xrt=self._xrt_ready_with_flm(),
            ort=self._ort_cpu_only(),
        )
        self.assertFalse(res["usable_for_asr"])
        self.assertTrue(any("XDNA1" in b for b in res["blockers"]))

    def test_full_stack_with_fastflowlm_is_ready(self) -> None:
        res = pa.evaluate_npu_readiness(
            accel_exists=True,
            sysfs_info=self._base_sysfs(),
            uapi_info=self._base_uapi(),
            memlock=self._memlock_ok(),
            xrt=self._xrt_ready_with_flm(),
            ort=self._ort_cpu_only(),
        )
        self.assertTrue(res["kernel_ready"])
        self.assertTrue(res["memlock_ready"])
        self.assertTrue(res["xrt_ready"])
        self.assertTrue(res["fastflowlm_available"])
        self.assertTrue(res["usable_for_asr"])
        self.assertEqual(res["status"], "ready")
        self.assertEqual(res["blockers"], [])

    def test_full_stack_with_vitisai_ep_is_ready(self) -> None:
        xrt_no_flm = self._xrt_ready_with_flm()
        xrt_no_flm["fastflowlm_path"] = None
        ort_vai = {
            "installed": True,
            "ort_version": "1.27.0",
            "providers": ["VitisAIExecutionProvider", "CPUExecutionProvider"],
        }
        res = pa.evaluate_npu_readiness(
            accel_exists=True,
            sysfs_info=self._base_sysfs(),
            uapi_info=self._base_uapi(),
            memlock=self._memlock_ok(),
            xrt=xrt_no_flm,
            ort=ort_vai,
        )
        self.assertTrue(res["usable_for_asr"])
        self.assertTrue(res["vitisai_ep_available"])
        self.assertEqual(res["status"], "ready")

    def test_missing_device_node_is_unavailable(self) -> None:
        sysfs = self._base_sysfs()
        sysfs["device_node_exists"] = False
        sysfs["driver"] = None
        res = pa.evaluate_npu_readiness(
            accel_exists=False,
            sysfs_info=sysfs,
            uapi_info=None,
            memlock=self._memlock_ok(),
            xrt=self._xrt_missing(),
            ort=self._ort_cpu_only(),
        )
        self.assertFalse(res["kernel_ready"])
        self.assertFalse(res["usable_for_asr"])
        self.assertEqual(res["status"], "unavailable")


class TestLiveHostSmoke(unittest.TestCase):
    """Run the CLI read-only on this machine and verify schema + privacy hygiene."""

    def test_cli_json_smoke(self) -> None:
        script = HARDWARE_DIR / "probe_acceleration.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["schema_version"], 1)
        self.assertGreater(data["cpu"]["logical_cpus"], 0)
        self.assertIn("amd_npu", data)
        readiness = data["amd_npu"]["readiness"]
        self.assertIn(readiness["status"], {"ready", "kernel_only_blocked", "unavailable"})
        if not readiness["usable_for_asr"]:
            self.assertGreater(len(readiness["blockers"]), 0)
        # Privacy check: user home directory must not leak raw into JSON output
        home = str(Path.home())
        self.assertNotIn(home, proc.stdout)

    def test_cli_human_and_skip_npu(self) -> None:
        script = HARDWARE_DIR / "probe_acceleration.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--skip-npu"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Inkwisp Hardware & Acceleration Diagnostic", proc.stdout)
        self.assertIn("Backend Recommendations:", proc.stdout)


if __name__ == "__main__":
    unittest.main()
