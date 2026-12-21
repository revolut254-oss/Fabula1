import json
import unittest
from pathlib import Path
import fabula as f
import benchmark as b
from test_fabula import response, obj

class StrictRecovery(unittest.TestCase):
    def checked(self, cat, text, quote=None, facts=None):
        return f.validate_response(response(cat,quote or text,facts),text)[0][0]

    def test_actual_v12_raw_replay(self):
        cases={c["id"]:c for c in json.loads((f.ROOT/"examples"/"benchmark_cases.json").read_text(encoding="utf-8"))}
        raw=json.loads((Path(__file__).parent/"replay_v12.json").read_text(encoding="utf-8"))
        self.assertEqual(len(raw),16)
        for rec in raw:
            with self.subTest(case=rec["id"]):
                c=cases[rec["id"]]
                issues,_=f.validate_response(rec["raw"],c["text"])
                result=b.evaluate(c["expected"],issues)
                self.assertTrue(result["passed"],result["mismatches"])

    def test_capitalized_relation_prefix_removed(self):
        text="Сестра Примерова Анна Олеговна получает медицинскую помощь, но лечение некачественное."
        facts={"name":obj("сестра Примерова Анна Олеговна"),
               "relation":obj("sister","сестра")}
        result=self.checked("medical_inadequate",text,facts=facts)
        self.assertEqual(result["facts"]["name"],obj("Примерова Анна Олеговна"))
        self.assertEqual(result["facts"]["relation"],obj("sister","Сестра"))

    def test_relation_without_name_is_not_name(self):
        text="Моей матери вообще не оказывают медицинскую помощь."
        result=self.checked("medical_none",text,facts={"relation":obj("mother","моя мать"),
            "name":obj("Моей матери")})
        self.assertIsNone(result["facts"]["name"])
        self.assertEqual(result["facts"]["relation"],obj("mother","Моей матери"))

    def test_never_accept_unrelated_name_prefix(self):
        text="Моя сестра Примерова Анна Олеговна не получила ДД."
        result=self.checked("dd_missing",text,facts={"name":obj("Чужая Примерова Анна Олеговна")})
        self.assertIsNone(result["facts"]["name"])
        self.assertIsNone(result["facts"]["relation"])

    def test_do_not_repair_fabricated_quote(self):
        text="Мой брат Примеров Олег Петрович не получил ДД."
        result=self.checked("dd_missing",text,facts={"name":obj("Примеров Олег Петрович","проверенный Примеров Олег Петрович")})
        self.assertIsNone(result["facts"]["name"])

    def test_later_clause_new_person_not_bridged(self):
        text="Моему супругу выплатили пособие, а соседу не предоставляют отпуск."
        result=self.checked("leave_denied",text,quote="не предоставляют отпуск")
        self.assertIsNone(result["facts"]["relation"])

    def test_code_fix_requires_same_literal_relation(self):
        text="Моей сестре не предоставляют отпуск."
        result=self.checked("leave_denied",text,facts={"relation":obj("husband","Моей сестре")})
        self.assertEqual(result["facts"]["relation"],obj("sister","Моей сестре"))
        result=self.checked("leave_denied",text,facts={"relation":obj("husband","мой муж")})
        self.assertIsNone(result["facts"]["relation"])

    def test_case_quote_must_be_unique(self):
        self.assertIsNone(f.unique_case_quote("Мой муж. МОЙ МУЖ.","мой муж"))
        self.assertIsNone(f.unique_case_quote("мужчина","муж"))

    def two(self,first,second,secondfacts=None,cat="dd_missing"):
        raw=response(cat,first)
        raw["issues"]+=response("leave_denied",second,secondfacts)["issues"]
        return f.validate_response(raw,first+" "+second)[0]

    def test_immediate_feminine_pronoun(self):
        issues=self.two("Моя дочь не получила денежное довольствие.","Также ей не предоставляют отпуск.")
        self.assertEqual(issues[1]["facts"]["relation"],obj("daughter","Моя дочь"))

    def test_pronoun_gender_mismatch(self):
        issues=self.two("Моя дочь не получила денежное довольствие.","Также ему не предоставляют отпуск.")
        self.assertIsNone(issues[1]["facts"]["relation"])

    def test_two_people_no_propagation(self):
        issues=self.two("Мой сын не получил денежное довольствие.","Также моему брату не предоставляют отпуск.")
        self.assertNotEqual(issues[1]["facts"]["relation"],obj("son","Мой сын"))

    def test_intervening_sentence_no_propagation(self):
        issues=self.two("Мой брат не получил денежное довольствие. Упоминаю соседа.","Также ему не предоставляют отпуск.")
        self.assertIsNone(issues[1]["facts"]["relation"])

    def test_contradictory_model_fact_not_overwritten(self):
        issues=self.two("Мой брат не получил денежное довольствие.","Также ему не предоставляют отпуск.",{"relation":obj("father","мой отец")})
        self.assertIsNone(issues[1]["facts"]["relation"])

    def test_no_copy_name_or_other_facts_across_issue(self):
        issues=self.two("Мой брат Примеров Олег Петрович не получил денежное довольствие.","Также ему не предоставляют отпуск.")
        self.assertEqual(issues[1]["facts"]["relation"],obj("brother","Мой брат"))
        self.assertIsNone(issues[1]["facts"]["name"])

if __name__=="__main__":
    unittest.main()
