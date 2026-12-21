import json
import unittest
from pathlib import Path
import fabula as f
import benchmark as b
from test_fabula import response, obj

class SeparateSubjects(unittest.TestCase):
    def two(self,first,second,category1="dd_missing",category2="leave_denied",quote1=None,quote2=None,facts1=None,facts2=None,reverse=False,extra=""):
        raw=response(category1,quote1 or first,facts1)
        raw["issues"]+=response(category2,quote2 or second,facts2)["issues"]
        if reverse: raw["issues"].reverse()
        return f.validate_response(raw,first+" "+second+extra)[0]

    def test_v13_actual_replay(self):
        datasets={name:{c["id"]:c for c in json.loads((f.ROOT/"examples"/name).read_text(encoding="utf-8"))}
                  for name in ("benchmark_cases.json","benchmark_holdout.json")}
        recs=json.loads((Path(__file__).parent/"replay_v13.json").read_text(encoding="utf-8"))
        self.assertEqual(len(recs),26)
        for rec in recs:
            with self.subTest(case=rec["id"]):
                c=datasets[rec["dataset"]][rec["id"]]
                issues,_=f.validate_response(rec["raw"],c["text"])
                result=b.evaluate(c["expected"],issues)
                self.assertTrue(result["passed"],result["mismatches"])

    def test_separate_subjects(self):
        issues=self.two("Мой отец не получил ДД.","Моей сестре не дали отпуск.")
        self.assertEqual(issues[0]["facts"]["relation"],obj("father","Мой отец"))
        self.assertEqual(issues[1]["facts"]["relation"],obj("sister","Моей сестре"))
        for issue in issues:
            self.assertIsNone(issue["facts"]["name"])
            self.assertIsNone(issue["facts"]["unit"])
            self.assertIn("relation",issue["derived_fields"])

    def test_separate_subjects_reversed_order(self):
        issues=self.two("Моему отцу не оказывают медицинскую помощь.","Моей сестре не предоставили отпуск.",
                        category1="medical_none",reverse=True)
        self.assertEqual(issues[0]["facts"]["relation"],obj("sister","Моей сестре"))
        self.assertEqual(issues[1]["facts"]["relation"],obj("father","Моему отцу"))

    def test_separate_subjects_same_category(self):
        issues=self.two("Моя сестра не получила денежное довольствие.","Моему брату не выплатили ДД.",
                        category2="dd_missing")
        self.assertEqual(issues[0]["facts"]["relation"]["value"],"sister")
        self.assertEqual(issues[1]["facts"]["relation"]["value"],"brother")

    def test_separate_partial_quote_no_inference(self):
        issues=self.two("Мой отец не получил ДД.","Моей сестре не дали отпуск.",quote1="не получил ДД")
        self.assertIsNone(issues[0]["facts"]["relation"])
        self.assertIsNone(issues[1]["facts"]["relation"])

    def test_separate_reported_speech_no_inference(self):
        issues=self.two("Моя сестра сообщила, что её муж не получил ДД.","Моему брату не предоставили отпуск.")
        self.assertIsNone(issues[0]["facts"]["relation"])
        self.assertIsNone(issues[1]["facts"]["relation"])

    def test_separate_new_subject_in_clause_no_inference(self):
        issues=self.two("Моя сестра получила пособие, но её муж не получил ДД.","Моему брату не предоставили отпуск.")
        self.assertIsNone(issues[0]["facts"]["relation"])

    def test_separate_contradictory_name_no_inference(self):
        issues=self.two("Моя сестра не получила ДД.","Моему брату не предоставили отпуск.",
                        facts1={"name":obj("Примеров Иван Петрович")})
        self.assertIsNone(issues[0]["facts"]["relation"])
        self.assertIsNone(issues[1]["facts"]["relation"])

    def test_separate_contradictory_relation_no_inference(self):
        issues=self.two("Моя сестра не получила ДД.","Моему брату не предоставили отпуск.",
                        facts1={"relation":obj("father","мой отец")})
        self.assertIsNone(issues[0]["facts"]["relation"])
        self.assertIsNone(issues[1]["facts"]["relation"])

    def test_separate_with_third_sentence_no_inference(self):
        issues=self.two("Моя сестра не получила ДД.","Моему брату не предоставили отпуск.",
                        extra=" Друг мой тоже обратился.")
        self.assertIsNone(issues[0]["facts"]["relation"])
        self.assertIsNone(issues[1]["facts"]["relation"])

    def test_separate_bad_case_no_inference(self):
        issues=self.two("Моя сестра не получила ДД.","Моего брата не предоставили отпуск.")
        self.assertIsNone(issues[0]["facts"]["relation"])
        self.assertIsNone(issues[1]["facts"]["relation"])

if __name__=="__main__":
    unittest.main()
