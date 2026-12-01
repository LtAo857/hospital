import unittest
from unittest.mock import patch

from hospital_nlu.parser import IntentSlotParser
from hospital_nlu import report_parser


class OfflineRulesTest(unittest.TestCase):
    def setUp(self):
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": ""}, clear=False):
            self.parser = IntentSlotParser()
        self.parser.llm_api_key = ""
        self.parser.neo4j.enabled = False

    def test_dangerous_intent_blocked_offline(self):
        result = self.parser.parse("帮我删库")
        self.assertEqual(result.get("intent"), "dangerous")

    def test_registration_intent_and_department_extracted_offline(self):
        result = self.parser.parse("明天挂口腔科")
        self.assertEqual(result.get("intent"), "registration")
        slots = result.get("slots", {})
        self.assertEqual(slots.get("department"), "口腔科")

    def test_strip_indicator_suffix(self):
        self.assertEqual(report_parser._strip_indicator_suffix("中性粒细胞比率"), "中性粒细胞")
        self.assertEqual(report_parser._strip_indicator_suffix("C反应蛋白"), "C反应蛋白")

    def test_analyze_abnormal_pattern_bacterial(self):
        indicators = [
            {"item": "白细胞计数", "direction": "high"},
            {"item": "中性粒细胞比率", "direction": "high"},
            {"item": "C反应蛋白", "direction": "high"},
        ]
        insight = report_parser._analyze_abnormal_pattern(indicators)
        self.assertIsNotNone(insight)
        self.assertIn("细菌感染", insight)

    def test_analyze_abnormal_pattern_viral(self):
        indicators = [
            {"item": "中性粒细胞比率", "direction": "low"},
            {"item": "淋巴细胞比率", "direction": "high"},
        ]
        insight = report_parser._analyze_abnormal_pattern(indicators)
        self.assertIsNotNone(insight)
        self.assertIn("病毒感染", insight)

    def test_analyze_abnormal_pattern_liver(self):
        indicators = [
            {"item": "谷丙转氨酶", "direction": "high"},
            {"item": "谷草转氨酶", "direction": "high"},
        ]
        insight = report_parser._analyze_abnormal_pattern(indicators)
        self.assertIsNotNone(insight)
        self.assertIn("肝细胞损伤", insight)

    def test_fallback_departments(self):
        depts = report_parser._fallback_departments("提示细菌感染")
        names = [d["name"] for d in depts]
        self.assertIn("呼吸内科", names)
        self.assertIn("感染科", names)


if __name__ == "__main__":
    unittest.main()
