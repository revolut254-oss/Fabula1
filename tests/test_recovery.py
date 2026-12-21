import copy
import unittest
import fabula as f
from test_fabula import response, obj, SEARCH, SEARCH_FACTS, SEARCH_MARKERS

class Recovery(unittest.TestCase):
    def screenshot_response(self):
        facts=copy.deepcopy(SEARCH_FACTS)
        facts["name"]=obj("Тестова Иван Петрович","Тестова Ивана Петровича")
        facts["relation"]=obj("husband","мой муж")
        return response("search",SEARCH,facts,SEARCH_MARKERS)

    def test_exact_model_response_from_mac(self):
        issues,w=f.validate_response(self.screenshot_response(),SEARCH)
        self.assertEqual(issues[0]["facts"]["name"]["value"],"Тестова Ивана Петровича")
        self.assertEqual(issues[0]["facts"]["relation"]["quote"],"моего мужа")
        self.assertEqual(issues[0]["fabula"],"О розыске супруга – в/сл по контракту в/ч 00001, ФИО: Тестова Ивана Петровича, 01.02.1980 г.р., СВО")
        self.assertTrue(any("восстановлена" in v for v in issues[0]["warnings"]))

    def test_no_repair_wrong_name(self):
        raw=self.screenshot_response()
        raw["issues"][0]["facts"]["name"]["value"]="Тестова Петр Петрович"
        issues,_=f.validate_response(raw,SEARCH)
        self.assertIsNone(issues[0]["facts"]["name"])
        self.assertIsNone(issues[0]["facts"]["relation"])

    def test_no_repair_wrong_relation(self):
        raw=self.screenshot_response()
        raw["issues"][0]["facts"]["relation"]=obj("wife","моя жена")
        issues,_=f.validate_response(raw,SEARCH)
        self.assertIsNone(issues[0]["facts"]["relation"])

    def test_no_repair_ambiguous_relationship(self):
        raw=self.screenshot_response()
        source=SEARCH+" Мой брат тоже направил обращение."
        issues,_=f.validate_response(raw,source)
        self.assertIsNone(issues[0]["facts"]["relation"])

    def test_no_repair_multiple_issues(self):
        raw=self.screenshot_response()
        raw["issues"]+=copy.deepcopy(raw["issues"])
        issues,_=f.validate_response(raw,SEARCH)
        self.assertIsNone(issues[0]["facts"]["relation"])
        self.assertIsNone(issues[0]["facts"]["name"])

    def test_no_repair_unanchored_name(self):
        raw=self.screenshot_response()
        raw["issues"][0]["facts"]["name"]["quote"]="Примерова Ивана Петровича"
        issues,_=f.validate_response(raw,SEARCH)
        self.assertIsNone(issues[0]["facts"]["name"])
        self.assertIsNone(issues[0]["facts"]["relation"])

    def test_no_repair_case_changes_root(self):
        self.assertFalse(f.same_name_case_only("Тестова Иван Николаевич","Тестова Ивана Петровича"))

    def test_explicit_wife_not_husband(self):
        source="Моя супруга Тестова Ирина Петровна не получила ДД."
        facts={"relation":obj("husband","Моя супруга")}
        issue=f.validate_response(response("dd_missing",source,facts),source)[0][0]
        self.assertEqual(issue["facts"]["relation"],obj("wife","Моя супруга"))
        self.assertIn("relation",issue["derived_fields"])

if __name__=="__main__":
    unittest.main()
