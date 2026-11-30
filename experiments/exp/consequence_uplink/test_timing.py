import unittest
from unittest.mock import patch

from .asof import INTENT, only_visible
from .timing import TimedChannel
from .wire import PERIOD, TTL, codec_for

REPORTS=dict(ran=dict(cell_max_bands=24,ue0_backlog_bytes=0),
             transport=dict(current_path="direct",direct_available=True,detour_available=True,
                            direct_queue_packets=20,detour_queue_packets=0,
                            direct_control_bits=77568,detour_control_bits=0,
                            direct_bps=10_000_000,detour_bps=100_000_000),
             core=dict(offered_video_bps=2_000_000,capacity_bps=3_000_000,burst_bytes=4120))
ACTION=dict(path_id="direct",ran_bands=4,upf_video_rate_bps=3_000_000)


class Timing(unittest.TestCase):
    def test_stage_timing_and_bytes(self):
        for inject in (False,True):
            with self.subTest(inject=inject), patch("consequence_uplink.timing.measured",
                     side_effect=lambda f,*args:(f(*args),7_000_000)):
                channel=TimedChannel(codec_for("rule"),inject)
                self.assertFalse(channel.send_and_advance(0,REPORTS))
                self.assertNotIn("core",channel.send_and_advance(PERIOD,REPORTS))
                delivered=channel.send_and_advance(2*PERIOD,REPORTS)
                self.assertEqual(delivered["core"]["source_ns"],0)
                self.assertEqual(delivered["core"]["arrival_ns"],(39 if inject else 25)*1_000_000)
                self.assertTrue(all(e["bits"]==128 for e in channel.events if e["type"]=="tx"))

    def test_expiry_includes_equality(self):
        value=dict(source_ns=0,arrival_ns=0,valid_until_ns=TTL,fields=REPORTS["ran"])
        model,audit=only_visible(TTL,ACTION,INTENT,{"ran":value})
        self.assertEqual(audit["ran"]["status"],"expired")
        self.assertIsNone(model["latest"]["ran"])


if __name__=="__main__":
    unittest.main()
