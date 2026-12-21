import json
import unittest
from pathlib import Path
from unittest.mock import patch
import fabula as f
from test_fabula import response, obj, SEARCH

class LiteralFallback(unittest.TestCase):
    def issue(self,category,source,quote=None,facts=None,markers=None):
        raw=response(category,source if quote is None else quote,facts,markers)
        return f.validate_response(raw,source)[0][0]

    def test_strict_schema_no_nullable_union(self):
        for fact in f.response_schema()["properties"]["issues"]["items"]["properties"]["facts"]["properties"].values():
            self.assertEqual(fact["type"],"object")
            self.assertNotIn("anyOf",fact)
        self.assertTrue(f.is_empty_fact({"value":"","quote":""}))

    def test_empty_model_facts(self):
        raw=response("search",SEARCH,
          {key:{"value":"","quote":""} for key in f.FACT_KEYS})
        issue=f.validate_response(raw,SEARCH)[0][0]
        self.assertEqual(issue["facts"]["name"]["value"],"Тестова Ивана Петровича")
        self.assertEqual(issue["facts"]["relation"]["value"],"husband")
        self.assertEqual(issue["facts"]["unit"]["value"],"00001")
        self.assertEqual(issue["facts"]["birth_date"]["value"],"01.02.1980")
        self.assertEqual(issue["facts"]["service"]["value"],"contract")
        self.assertEqual(issue["markers"][0]["value"],"СВО")
        self.assertEqual(len(issue["derived_fields"]),5)

    def test_avoid_other_person_same_letter(self):
        src="Мой муж, участник СВО, пропал. Командир служит в/ч 54321 по контракту."
        issue=self.issue("search",src,quote="Мой муж, участник СВО, пропал.")
        self.assertIsNone(issue["facts"]["unit"])
        self.assertIsNone(issue["facts"]["service"])

    def test_avoid_multiple_named_people(self):
        src="Мой брат Тестов Иван Петрович пропал на СВО. С ним был Примеров Петр Иванович."
        issue=self.issue("search",src)
        self.assertIsNone(issue["facts"]["name"])
        self.assertIsNone(issue["facts"]["relation"])

    def test_avoid_multiple_relations(self):
        src="Мой муж участник СВО пропал. Мой брат просит помочь."
        issue=self.issue("search",src)
        self.assertIsNone(issue["facts"]["relation"])

    def test_avoid_negative_svo(self):
        src="Мой муж не участвует в СВО, но ему не предоставляют отпуск."
        issue=self.issue("leave_denied",src)
        self.assertNotIn("СВО",[m["value"] for m in issue["markers"]])

    def test_avoid_negative_contract(self):
        src="Мой муж не служит по контракту, но ему не предоставляют отпуск."
        issue=self.issue("leave_denied",src)
        self.assertIsNone(issue["facts"]["service"])

    def test_avoid_negated_relationship(self):
        src="Это не мой муж, гражданин Петров Иван Иванович. Ему не дают отпуск."
        issue=self.issue("leave_denied",src)
        self.assertIsNone(issue["facts"]["relation"])

    def test_unrelated_category_quote_not_repaired(self):
        issue=self.issue("captivity",SEARCH,quote="В плену украинской стороной")
        self.assertTrue(issue["category_blocked"])

    def test_recover_exact_sentence(self):
        src="Моему супругу в/сл по контракту не выплатили региональную выплату Нижегородской области."
        issue=self.issue("regional_payment",src,quote="Мой муж не получил выплату")
        self.assertFalse(issue["category_blocked"])
        self.assertEqual(issue["category_quote"],src)
        self.assertEqual(issue["facts"]["region"]["value"],"Нижегородской области")

    def test_payments_combined(self):
        src="Мой сын, участвующий в СВО, получил ранение. Он не получил ЕДВ и страховые выплаты по ранению."
        issue=self.issue("edv_injury",src)
        self.assertEqual(issue["category"],"edv_insurance_injury")

    def test_wrong_dd_edv_not_confused(self):
        src="Мой муж не получил денежное довольствие."
        issue=self.issue("edv_injury",src)
        self.assertEqual(issue["category"],"dd_missing")

    def test_raw_only_when_requested(self):
        raw=response("search",SEARCH)
        with patch.object(f,"infer",return_value=(raw,{})):
            default=f.analyze(f.SourceText(SEARCH,["txt"],[],None))
            synthetic=f.analyze(f.SourceText(SEARCH,["synthetic"],[],None),capture_raw=True)
        self.assertNotIn("raw_model_response",default)
        self.assertEqual(synthetic["raw_model_response"],raw)
        self.assertEqual(synthetic["stats"]["model_nonempty_fact_fields"],0)

if __name__=="__main__":
    unittest.main()
