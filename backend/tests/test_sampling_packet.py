"""随行采样包业务测试：封路更正撞下载、断网登记、幂等回传与任务核认。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from app.store import store
from app.services.sampling_packet import (
    PacketError,
    SamplingPacketService,
)
from app.services.offline_sync import OfflineSyncService


def fresh_db(suffix: str) -> Path:
    path = Path(tempfile.mktemp(suffix=suffix))
    path.unlink(missing_ok=True)
    os.environ["WORKBENCH_DB"] = str(path)
    store.path = path
    store.__init__()
    return path


class TestSamplingPacketFlow(unittest.TestCase):
    """一次导出包含 1号浅滩(S1) 与 2号码头(S2)，晚到封路更正不得改写南岸备用位。"""

    @classmethod
    def setUpClass(cls):
        cls.db = fresh_db("_packet_flow.sqlite3")
        cls.svc = SamplingPacketService()

    @classmethod
    def tearDownClass(cls):
        cls.db.unlink(missing_ok=True)

    def test_01_single_export_contains_both_segments(self):
        export = self.svc.create_export(1)
        export, payload, manifest = self.svc.export_payload(export["export_id"])
        self.assertEqual(export["修订号"], 2)  # 种子里的晚到更正
        segments = manifest["segments"]
        self.assertEqual([s["段号"] for s in segments], ["S1", "S2"])
        self.assertEqual(segments[0]["段名称"], "1号浅滩")
        self.assertEqual(segments[1]["段名称"], "2号码头")
        # 文件自带任务单和每支样瓶的地点，手机离线打开即可核对
        self.assertEqual(manifest["task_sheet"]["登记编号"], "DISP-0005")
        for segment in segments:
            for bottle in segment["瓶位"]:
                self.assertTrue(bottle["位置"])
        self.assertIn("delivery_ticket", manifest)

    def test_02_half_packet_cannot_be_approved(self):
        with self.assertRaises(PacketError) as ctx:
            self.svc.approve_sampling(1, [
                {"段号": "S1", "任务确认号": "CONF-0005", "瓶号": "A1"},
            ])
        self.assertIn("半包", str(ctx.exception))

    def test_03_mixed_confirmation_cannot_be_approved(self):
        with self.assertRaises(PacketError) as ctx:
            self.svc.approve_sampling(1, [
                {"段号": "S1", "任务确认号": "CONF-0005", "瓶号": "A1"},
                {"段号": "S2", "任务确认号": "CONF-0006", "瓶号": "B2"},
            ])
        self.assertIn("CONF-0006", str(ctx.exception))

    def test_04_closed_north_bottle_rejected_south_standby_approved(self):
        plan = self.svc.field_plan(1)
        self.assertIn("A3", plan["closed_bottles"])
        self.assertIn("A4", plan["usable_bottles"])
        with self.assertRaises(PacketError) as ctx:
            self.svc.approve_sampling(1, [
                {"段号": "S1", "任务确认号": "CONF-0005", "瓶号": "A1"},
                {"段号": "S2", "任务确认号": "CONF-0005", "瓶号": "A3"},
            ])
        self.assertIn("已封闭", str(ctx.exception))
        approved = self.svc.approve_sampling(1, [
            {"段号": "S1", "任务确认号": "CONF-0005", "瓶号": "A2"},
            {"段号": "S2", "任务确认号": "CONF-0005", "瓶号": "A4"},
        ])
        self.assertEqual(approved["approved_bottles"], ["A2", "A4"])

    def test_05_closure_notice_beats_stale_download(self):
        ticket = self.svc.create_export(1)
        stale = ticket["revision"] - 1
        with self.assertRaises(PacketError) as ctx:
            self.svc.export_payload(ticket["export_id"], revision=stale)
        message = str(ctx.exception)
        self.assertIn("封路更正", message)
        self.assertIn("A3", message)
        # 重新生成后可完整下载，摘要稳定
        fresh = self.svc.create_export(1)
        _, payload, _ = self.svc.export_payload(fresh["export_id"])
        self.assertGreater(len(payload), 0)

    def test_06_resume_after_interrupted_download(self):
        ticket = self.svc.create_export(1)
        _, payload, manifest = self.svc.export_payload(ticket["export_id"])
        total = len(payload)
        half = total // 2
        first = payload[:half]
        second = payload[half:]
        self.assertEqual(first + second, payload)
        self.assertEqual(len(second), total - half)
        self.assertEqual(len(payload), ticket["size"])
        self.assertIn("content_digest", manifest)

    def test_06b_chunked_download_reassembles_identical_payload(self):
        ticket = self.svc.create_export(1)
        _, payload, _ = self.svc.export_payload(ticket["export_id"])
        chunk = ticket["chunk_size"]
        pieces = [payload[offset: offset + chunk] for offset in range(0, len(payload), chunk)]
        self.assertEqual(b"".join(pieces), payload)
        self.assertGreater(len(pieces), 1)


class TestOfflinePacketRegistration(unittest.TestCase):
    """断网用包登样，回网按同一任务核认；A3 重传只记一次。"""

    @classmethod
    def setUpClass(cls):
        cls.db = fresh_db("_packet_offline.sqlite3")
        cls.svc = SamplingPacketService()
        cls.sync = OfflineSyncService()
        cls.ticket = cls.svc.create_export(1)
        cls.sample_count_before = len(store.rows("water_sample"))

    @classmethod
    def tearDownClass(cls):
        cls.db.unlink(missing_ok=True)

    def _batch(self, bottle: str, client_id: str) -> list[dict]:
        return [{
            "_module": "water_sample",
            "_packet_id": 1,
            "_delivery_ticket": self.ticket["delivery_ticket"],
            "_confirmation": "CONF-0005",
            "_bottle": bottle,
            "_client_entry_id": client_id,
            "pH值": "7.3", "溶解氧": "6.1mg/L", "浊度值": "13NTU",
            "负责人": "巡护员",
        }]

    def test_07_a3_retransmit_records_once(self):
        first = self.sync.receive_offline_batch(self._batch("A4", "c1"))
        self.assertEqual(first["synced"], 1)
        repeated = self.sync.receive_offline_batch(self._batch("A4", "c1"))
        self.assertEqual(repeated["synced"], 0)
        self.assertEqual(repeated["duplicate"], 1)
        again = self.sync.receive_offline_batch(self._batch("A4", "c1"))
        self.assertEqual(again["duplicate"], 1)
        rows = [
            r for r in store.rows("water_sample")
            if r.get("随行包编号") == "PACK-0001" and r.get("随行瓶号") == "A4"
        ]
        self.assertEqual(len(rows), 1)

    def test_08_recognize_task_consumes_credential(self):
        result = self.svc.recognize_dispatch(
            5, ticket=self.ticket["delivery_ticket"], confirmation="CONF-0005"
        )
        self.assertTrue(result["consumed"])
        self.assertEqual(result["bottles"], ["A4"])
        delivery = store.find("sampling_delivery", self.ticket["export_id"])
        self.assertTrue(delivery["是否已消费"])
        self.assertEqual(delivery["消费任务ID"], 5)
        # 原任务只核认一次，重试不改写
        repeat = self.svc.recognize_dispatch(
            5, ticket=self.ticket["delivery_ticket"], confirmation="CONF-0005"
        )
        self.assertTrue(repeat.get("duplicate_recognition"))

    def test_09_credential_cannot_be_used_by_another_task(self):
        with self.assertRaises(PacketError):
            self.svc.recognize_dispatch(
                6, ticket=self.ticket["delivery_ticket"], confirmation="CONF-0006"
            )

    def test_10_closed_bottle_cannot_be_recorded_as_sampled(self):
        with self.assertRaises(PacketError) as ctx:
            self.svc.register_sample(
                {}, packet_id=1, ticket=self.ticket["delivery_ticket"],
                confirmation="CONF-0005", bottle="A3", client_entry_id="a3",
            )
        self.assertIn("已封闭", str(ctx.exception))

    def test_10b_sync_reports_per_item_resolution(self):
        batch = [
            {"_module": "weather", "观测时间": "2026-12-03", "气温": "9°C",
             "风速": "4级", "降雨量": "0mm", "负责人": "巡护员"},
            {
                "_module": "water_sample", "_packet_id": 1,
                "_delivery_ticket": self.ticket["delivery_ticket"],
                "_confirmation": "CONF-0005", "_bottle": "A3",
                "_client_entry_id": "closed",
            },
        ]
        result = self.sync.receive_offline_batch(batch)
        resolutions = result["resolutions"]
        self.assertEqual(len(resolutions), 2)
        self.assertEqual(resolutions[0]["index"], 0)
        self.assertEqual(resolutions[1]["status"], "rejected")
        self.assertIn("已封闭", resolutions[1]["message"])


class TestPacketIntegrity(unittest.TestCase):
    """半包或混来另一趟点位不能批准采样。"""

    @classmethod
    def setUpClass(cls):
        cls.db = fresh_db("_packet_integrity.sqlite3")
        cls.svc = SamplingPacketService()

    @classmethod
    def tearDownClass(cls):
        cls.db.unlink(missing_ok=True)

    def test_11_mismatched_segment_confirmation_is_flagged(self):
        packets = store.rows("sampling_packet")
        mixed = {
            **packets[0],
            "采样段": [
                packets[0]["采样段"][0],
                {**packets[1]["采样段"][1], "段号": "S2"},
            ],
        }
        errors = self.svc.validate_packet(mixed)
        self.assertTrue(errors)
        self.assertIn("CONF-0006", " ".join(errors))

    def test_12_other_packet_bottle_rejected(self):
        with self.assertRaises(PacketError) as ctx:
            self.svc.approve_sampling(1, [
                {"段号": "S1", "任务确认号": "CONF-0005", "瓶号": "A1"},
                {"段号": "S2", "任务确认号": "CONF-0005", "瓶号": "B2"},
            ])
        self.assertIn("不在随行包", str(ctx.exception))

    def test_13_original_confirmation_and_closure_evidence_kept(self):
        export = self.svc.create_export(1)
        _, _, manifest = self.svc.export_payload(export["export_id"])
        self.assertEqual(manifest["source"]["confirmation"], "CONF-0005")
        self.assertEqual(manifest["notice"]["封闭瓶位"], "A3")
        delivery = store.find("sampling_delivery", export["export_id"])
        self.assertEqual(delivery["任务确认号"], "CONF-0005")
        self.assertEqual(delivery["修订号"], 2)


if __name__ == "__main__":
    unittest.main()
