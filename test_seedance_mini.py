import tempfile
import unittest
from pathlib import Path

import seedance_mini as kit


HERE = Path(__file__).resolve().parent


class CompilerTests(unittest.TestCase):
    def setUp(self):
        self.project = kit.load_project(HERE / "example.json")

    def test_example_compiles_all_deliverables(self):
        self.assertEqual(kit.inspect_project(self.project), [])
        outputs = kit.make_outputs(self.project)
        self.assertIn("00:00:45,000 --> 00:00:48,000", outputs["片尾黑底.srt"])
        self.assertIn("明早，这扇门你来开。", outputs["补录对白与时码.md"])
        self.assertNotIn("EP01_S02_纯画面.txt", outputs)
        for filename, text in outputs.items():
            if filename.endswith(".txt"):
                self.assertNotIn(self.project["end_card"]["text"], text)
                self.assertEqual(len([line for line in text.splitlines() if line.startswith("【")]), 11)

    def test_pure_output_preserves_actions_and_omits_dialogue(self):
        result = kit.make_outputs(self.project)
        self.assertIn("阿秀右手探进灯光", result["EP01_S01_A_纯画面.txt"])
        self.assertNotIn("明早，这扇门你来开。", result["EP01_S01_A_纯画面.txt"])
        self.assertIn("2.2—5.2秒", result["EP01_S01_A_纯画面.txt"])

    def test_opening_is_optional_and_matches_the_public_example(self):
        result = kit.make_outputs(self.project)
        self.assertTrue(result["EP01_S01_A.txt"].startswith(self.project["clips"][0]["opening"] + "\n"))
        self.assertTrue(result["EP01_S01_B.txt"].startswith("【任务类型】\n"))
        self.assertEqual((HERE / "example-output.md").read_text(encoding="utf-8"), result["正式提示词.md"])

    def test_visual_dialogue_leak_is_rejected(self):
        clip = self.project["clips"][0]
        clip["shots"][0]["action"] += clip["dialogue"][0]["text"]
        with self.assertRaisesRegex(kit.ProjectError, "混入对白"):
            kit.make_outputs(self.project)

    def test_same_scene_requires_matching_person_positions(self):
        self.project["clips"][1]["entry"]["cast"]["xiu"] = "已在街边"
        with self.assertRaisesRegex(kit.ProjectError, "角色 xiu"):
            kit.inspect_project(self.project)

    def test_held_prop_cannot_teleport_between_continuous_clips(self):
        self.project["clips"][1]["entry"]["props"]["key"]["holder"] = "cheng"
        with self.assertRaisesRegex(kit.ProjectError, "道具 key"):
            kit.inspect_project(self.project)

    def test_time_cut_with_declared_prop_condition_change(self):
        clip = self.project["clips"][2]
        clip["entry"]["props"]["key"]["condition"] = "早上出门前已取下绳结"
        with self.assertRaisesRegex(kit.ProjectError, "道具 key"):
            kit.inspect_project(self.project)
        clip["transition"]["prop_changes"] = {"key": "过夜后绳结取下，镜头直接接新的状态。"}
        self.assertEqual(kit.inspect_project(self.project), [])

    def test_shots_cannot_skip_a_second(self):
        self.project["clips"][0]["shots"][1]["start_ms"] = 7500
        with self.assertRaisesRegex(kit.ProjectError, "连续"):
            kit.inspect_project(self.project)

    def test_dialogue_cannot_overlap_or_switch_to_listener(self):
        clip = self.project["clips"][0]
        clip["dialogue"].append({**clip["dialogue"][0], "start_ms": 4500, "end_ms": 6700})
        with self.assertRaisesRegex(kit.ProjectError, "重叠"):
            kit.inspect_project(self.project)
        clip["dialogue"].pop()
        clip["shots"][0]["visible"].remove("cheng")
        with self.assertRaisesRegex(kit.ProjectError, "出镜名单"):
            kit.inspect_project(self.project)

    def test_offscreen_speaker_image_is_not_bound(self):
        clip = self.project["clips"][0]
        for shot in clip["shots"]:
            shot["visible"].remove("cheng")
        clip["dialogue"][0]["mode"] = "off-camera"
        self.project["cast"]["cheng"]["image"] = "程师傅.png"
        self.assertEqual(kit.inspect_project(self.project), [])
        prompt = kit.make_outputs(self.project)["EP01_S01_A.txt"]
        self.assertIn("本人画外音", prompt)
        self.assertNotIn("程师傅.png", prompt)

    def test_reference_names_do_not_leak_paths_or_duplicate_faces(self):
        cast = self.project["cast"]
        cast["xiu"]["image"] = "D:/private/portrait.png"
        with self.assertRaises(kit.ProjectError):
            kit.inspect_project(self.project)
        cast["xiu"]["image"] = "甲.png"
        cast["cheng"]["image"] = "甲.PNG"
        with self.assertRaisesRegex(kit.ProjectError, "同一张"):
            kit.inspect_project(self.project)

    def test_asset_directory_checks_actual_names(self):
        self.project["cast"]["xiu"]["image"] = "阿秀：参考.png"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(kit.ProjectError, "找不到"):
                kit.inspect_project(self.project, root)
            (root / "阿秀：参考.png").touch()
            self.assertEqual(kit.inspect_project(self.project, root), [])

    def test_export_keeps_prior_output(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "export"
            kit.export({"clip.txt": "first"}, target)
            with self.assertRaisesRegex(kit.ProjectError, "避免覆盖"):
                kit.export({"clip.txt": "second"}, target)
            self.assertEqual((target / "clip.txt").read_text(encoding="utf-8"), "first")

    def test_pacing_is_a_warning(self):
        self.project["clips"][0]["dialogue"][0]["end_ms"] = 2400
        self.assertEqual(len(kit.inspect_project(self.project)), 1)

    def test_duplicate_json_fields_do_not_disappear(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.json"
            path.write_text('{"version": 1, "version": 2}', encoding="utf-8")
            with self.assertRaisesRegex(kit.ProjectError, "重复"):
                kit.load_project(path)


if __name__ == "__main__":
    unittest.main()
