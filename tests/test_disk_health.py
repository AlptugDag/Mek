import os
import plistlib
import tempfile
import unittest
from types import SimpleNamespace

from jarvisd.disk_health import inspect_disk, nvme_wear_stats, record_tbw_sample, verify_volume


class DiskHealthTests(unittest.TestCase):
    def test_smart_failure_is_reported(self):
        payload = plistlib.dumps({"DeviceIdentifier": "disk3s1", "VolumeName": "Macintosh HD",
                                  "SMARTStatus": "Failing"})
        result = inspect_disk(lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=payload, stderr=b""))

        self.assertEqual(result["device"], "disk3s1")
        self.assertIn("arıza", result["warning"])

    def test_unsupported_smart_is_not_a_failure(self):
        payload = plistlib.dumps({"DeviceIdentifier": "disk3s1", "VolumeName": "Macintosh HD"})
        result = inspect_disk(lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=payload, stderr=b""))

        self.assertEqual(result["smart"], "Not Supported")
        self.assertIsNone(result["warning"])

    def test_volume_verification_does_not_repair(self):
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0, stdout="The volume was verified.", stderr="")

        result = verify_volume(runner)

        self.assertTrue(result["ok"])
        self.assertEqual(calls, [["diskutil", "verifyVolume", "/"]])

    def test_native_diskutil_nvme_smart_and_tbw_rate(self):
        payload = plistlib.dumps({
            "SMARTDeviceSpecificKeysMayVaryNotGuaranteed": {
                "PERCENTAGE_USED": 7,
                "AVAILABLE_SPARE": 100,
                "DATA_UNITS_WRITTEN_0": 354809107,
                "DATA_UNITS_WRITTEN_1": 0,
                "DATA_UNITS_READ_0": 325323566,
                "DATA_UNITS_READ_1": 0,
                "POWER_ON_HOURS_0": 1673,
                "POWER_ON_HOURS_1": 0,
                "POWER_CYCLES_0": 2968,
                "POWER_CYCLES_1": 0,
                "UNSAFE_SHUTDOWNS_0": 153,
                "UNSAFE_SHUTDOWNS_1": 0,
                "MEDIA_ERRORS_0": 0,
                "MEDIA_ERRORS_1": 0,
                "TEMPERATURE": 303,
            }
        })
        with tempfile.TemporaryDirectory() as td:
            state_p = os.path.join(td, "wear.json")
            # 1 gün önce 181.56 TB yazılmış olsun
            record_tbw_sample(181.56, state_path=state_p, now=1_000_000)
            stats = nvme_wear_stats(
                runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout=payload, stderr=b""),
                state_path=state_p,
            )
            self.assertEqual(stats["source"], "diskutil")
            self.assertEqual(stats["percentage_used"], 7)
            self.assertEqual(stats["tbw"], 181.66)
            self.assertEqual(stats["temperature_c"], 29.9)
            self.assertIsNotNone(stats["daily_write_gb"])


if __name__ == "__main__":
    unittest.main()