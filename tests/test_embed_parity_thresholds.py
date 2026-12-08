"""出版评测 luoke-search.embed 的线：两条 JPEG（photo-140、frame-70）0.998，文字、PNG、声音 0.999；结果里记每条的线，
发布脚本的汇总按每条的线数分（tools/embed_parity.py、tools/release.py 的 summarize_embed_parity、tools/release_evals.json）。
    python3 -m unittest tests.test_embed_parity_thresholds"""
import io
import json
import math
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import embed_parity as ep  # noqa: E402
import release as rel  # noqa: E402

TEXTS = ["query", "query-zh", "document"]
MEDIA = ["screen-280", "photo-140", "frame-70", "speech"]


def at(c: float) -> list:
    """和 [1, 0] 的余弦正好是 c 的向量。"""
    return [c, math.sqrt(1 - c * c)]


class ThresholdTest(unittest.TestCase):
    def test_jpeg_cases_get_the_wider_line(self):
        self.assertEqual((ep.AGREEMENT, ep.JPEG_AGREEMENT), (0.999, 0.998))
        self.assertEqual({n: ep.threshold_for(n) for n in ep.MEDIA},
                         {"screen-280": 0.999, "photo-140": 0.998, "frame-70": 0.998, "speech": 0.999})
        for name in ("query", "query-zh", "document-long", "unknown"):
            self.assertEqual(ep.threshold_for(name), 0.999)

    def test_check_uses_each_case_line(self):
        ref = {n: [1.0, 0.0] for n in TEXTS + MEDIA}
        good = {n: [1.0, 0.0] for n in TEXTS + MEDIA}
        self.assertTrue(ep.check(ref, dict(good, **{"frame-70": at(0.99876)}))[0])     # 12-02 验证 A 的 128 档：过
        self.assertTrue(ep.check(ref, dict(good, **{"photo-140": at(0.99938)}))[0])
        self.assertFalse(ep.check(ref, dict(good, **{"frame-70": at(0.9979)}))[0])     # 低于 0.998：不过
        self.assertFalse(ep.check(ref, dict(good, **{"photo-140": at(0.9979)}))[0])
        self.assertFalse(ep.check(ref, dict(good, **{"query": at(0.9989)}))[0])        # 文字仍是 0.999
        self.assertFalse(ep.check(ref, dict(good, **{"screen-280": at(0.9989)}))[0])   # PNG 仍是 0.999
        self.assertFalse(ep.check(ref, dict(good, **{"speech": at(0.9989)}))[0])       # 声音仍是 0.999
        self.assertFalse(ep.check(ref, dict(good, **{"frame-70": at(0.99876)}), threshold=0.999)[0])   # 显式给线：一视同仁

    def test_result_records_each_line_and_summary_counts_by_it(self):
        ref = {"made_with": "test", "vector_version": 1}
        cos = {"query": 0.99989, "query-zh": 0.9999, "document": 0.99977, "screen-280": 0.99978,
               "photo-140": 0.99938, "frame-70": 0.99876, "speech": 0.99986}
        rows = list(cos.items())
        doc = ep.result_doc(ref, "v1", list(cos), rows, True, {"tier": "128"}, {"ms": 10.0}, True)
        self.assertEqual((doc["threshold"], doc["jpeg_threshold"]), (0.999, 0.998))
        self.assertEqual({r["name"]: r["threshold"] for r in doc["rows"]},
                         {n: (0.998 if n in ("photo-140", "frame-70") else 0.999) for n in cos})
        s = rel.summarize_embed_parity(doc)
        self.assertEqual((s["hard_ok"], s["score"], s["score_max"]), (True, 7, 7))
        self.assertEqual(s["detail"]["thresholds"]["frame-70"], 0.998)
        spec = {"floor": None, "tolerance": 0}
        self.assertEqual(rel.judge(s, None, spec)["verdict"], "pass")
        low = ep.result_doc(ref, "v1", list(cos), rows[:-2] + [("frame-70", 0.9979), ("speech", 0.99986)], False,
                            {"tier": "128"}, {}, True)
        self.assertEqual(rel.summarize_embed_parity(low)["score"], 6)
        # 旧结果（rows 里没有线）照整份的 threshold 数分，和以前一样
        old = {"rows": [{"name": n, "cosine": c} for n, c in rows], "threshold": 0.999, "expected": 7, "ok": False, "error": None}
        s = rel.summarize_embed_parity(old)
        self.assertEqual(s["score"], 6)
        self.assertNotIn("thresholds", s["detail"])
        # 新旧行混在一起（有的行记了线、有的没记）：没记的用整份的 threshold，不出错
        mixed = dict(old, rows=[dict(r, threshold=ep.threshold_for(r["name"])) if r["name"] in ("frame-70", "photo-140") else r
                                for r in old["rows"]])
        s = rel.summarize_embed_parity(mixed)
        self.assertEqual(s["score"], 7)
        self.assertEqual(s["detail"]["thresholds"], {n: (0.998 if n in ("photo-140", "frame-70") else 0.999) for n in cos})

    def test_main_end_to_end_with_media(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, ep.TEXTS), "w", encoding="utf-8") as f:
            json.dump({"texts": [{"name": n, "input": f"input {n}"} for n in TEXTS]}, f)
        vec_path = os.path.join(d, "vectors.json")
        with open(vec_path, "w") as f:
            json.dump({"made_with": "test", "vector_version": 1, "vectors": {n: [1.0, 0.0] for n in TEXTS + MEDIA}}, f)
        for fname in ("screen.png", "photo.jpg", "speech.wav"):
            with open(os.path.join(d, fname), "wb") as f:
                f.write(b"x")
        state = {}

        class FakeClient:
            def __init__(self, accessory, socket_path=None):
                pass

            def tasks(self):
                return {"tier": "128", "tasks": {ep.TASK: {"status": "available", "params": {"image_batch": 8, "audio_batch": 2}}}}

            def warmup(self, task):
                return {"accepted": True}

            def embed(self, task, texts, priority="background"):
                vecs = [[1.0, 0.0] for _ in texts]
                if state.get("text"):
                    vecs[0] = at(state["text"])
                return {"vectors": vecs, "dims": 2, "ms": 1.0}

            def embed_inputs(self, task, inputs, priority="background"):
                vecs = {n: [1.0, 0.0] for n in MEDIA}
                vecs["frame-70"] = at(state["frame"])
                return {"vectors": [vecs[n] for n in MEDIA], "ms": 1.0}

        from luoke_core import client
        real = client.HubClient
        client.HubClient = FakeClient
        out = os.path.join(d, "r.json")

        def run(**kw):
            state.clear()
            state.update(kw)
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = ep.main(["--socket", "/nonexistent.sock", "--vectors", vec_path, "--media", "auto", "--result", out])
            with open(out, encoding="utf-8") as f:
                return code, json.load(f), buf.getvalue()
        try:
            code, r, text = run(frame=0.99876)
            self.assertEqual((code, r["ok"], r["expected"]), (0, True, 7))
            self.assertEqual({x["name"]: x["threshold"] for x in r["rows"]}["frame-70"], 0.998)
            self.assertIn("frame-70", text)
            self.assertIn("线 0.998", text)
            code, r, _ = run(frame=0.9979)
            self.assertEqual((code, r["ok"]), (1, False))
            code, r, _ = run(frame=0.99876, text=0.9989)
            self.assertEqual((code, r["ok"]), (1, False))
        finally:
            client.HubClient = real

    def test_eval_table_states_the_lines(self):
        with open(os.path.join(ROOT, "tools", "release_evals.json"), encoding="utf-8") as f:
            spec = json.load(f)["luoke-search.embed"]
        for needle in ("0.999", "0.998", "photo-140", "frame-70", "screen-280"):
            self.assertIn(needle, spec["hard"])
        self.assertIn("0.998", spec["_说明"])


if __name__ == "__main__":
    unittest.main()
