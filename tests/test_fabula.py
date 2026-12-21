import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fabula as f


def obj(value, quote=None):
    return {"value":value,"quote":quote if quote is not None else value}


def response(category, quote, facts=None, markers=None):
    return {"issues":[{"category":category,"quote":quote,
                        "facts":{k:(facts or {}).get(k) for k in f.FACT_KEYS},
                        "markers":markers or []}]}


SEARCH="Прошу найти моего мужа Тестова Ивана Петровича, 01.02.1980 г.р. Он в/сл по контракту в/ч 00001 и участник СВО."
SEARCH_FACTS={
    "relation":obj("husband","моего мужа"),
    "name":obj("Тестова Ивана Петровича"),
    "birth_date":obj("01.02.1980","01.02.1980 г.р."),
    "unit":obj("00001","в/ч 00001"),
    "service":obj("contract","по контракту"),
}
SEARCH_MARKERS=[obj("СВО","участник СВО")]


class Verification(unittest.TestCase):
    def checked(self,raw,source):
        issues,w=f.validate_response(raw,source)
        self.assertEqual(len(issues),1,w)
        return issues[0]

    def test_rules_compile(self):
        f.read_rules()

    def test_search_exact(self):
        issue=self.checked(response("search",SEARCH,SEARCH_FACTS,SEARCH_MARKERS),SEARCH)
        self.assertEqual(issue["fabula"],"О розыске супруга – в/сл по контракту в/ч 00001, ФИО: Тестова Ивана Петровича, 01.02.1980 г.р., СВО")

    def test_wrong_name(self):
        bad=dict(SEARCH_FACTS,name=obj("Тестов Иван Петрович"))
        issue=self.checked(response("search",SEARCH,bad,SEARCH_MARKERS),SEARCH)
        self.assertIsNone(issue["facts"]["name"])
        self.assertNotIn("Тестов Иван Петрович",issue["fabula"])

    def test_wrong_number(self):
        bad=dict(SEARCH_FACTS,unit=obj("00002","в/ч 00001"))
        issue=self.checked(response("search",SEARCH,bad,SEARCH_MARKERS),SEARCH)
        self.assertIsNone(issue["facts"]["unit"])
        self.assertNotIn("00002",issue["fabula"])

    def test_no_birth_from_event(self):
        source=SEARCH+" Он пропал 04.05.2025."
        bad=dict(SEARCH_FACTS,birth_date=obj("04.05.2025","пропал 04.05.2025"))
        issue=self.checked(response("search",source,bad),source)
        self.assertIsNone(issue["facts"]["birth_date"])

    def test_impossible_date(self):
        src=SEARCH.replace("01.02.1980","31.02.1980")
        bad=dict(SEARCH_FACTS,birth_date=obj("31.02.1980","31.02.1980 г.р."))
        self.assertIsNone(self.checked(response("search",src,bad),src)["facts"]["birth_date"])

    def test_unsupported_category_quote(self):
        issue=self.checked(response("captivity","Украинской стороной удерживается в плену."),SEARCH)
        self.assertIsNone(issue["fabula"])

    def test_captivity_uncertainty(self):
        src="Возможно, мой муж в плену украинской стороны. Никаких подтверждений нет."
        self.assertIsNone(self.checked(response("captivity",src),src)["fabula"])

    def test_partial_not_full(self):
        source="Муж не получил денежное довольствие полностью: часть перечислили."
        issue=self.checked(response("dd_missing","Муж не получил денежное довольствие",{"relation":obj("husband","Муж")}),source)
        self.assertIsNone(issue["fabula"])
        issue=self.checked(response("dd_partial",source,{"relation":obj("husband","Муж")}),source)
        self.assertEqual(issue["fabula"],"О неполучении части ДД супругом")

    def test_medical_distinction(self):
        src="Брат получает медицинскую помощь, но лечение некачественное."
        issue=self.checked(response("medical_inadequate",src,{"relation":obj("brother","Брат")}),src)
        self.assertEqual(issue["fabula"],"О ненадлежащем оказании медпомощи брату")
        self.assertIsNone(self.checked(response("medical_none",src),src)["fabula"])

    def test_medical_absent(self):
        src="Супругу вообще не оказывают медицинскую помощь."
        issue=self.checked(response("medical_none",src,{"relation":obj("husband","Супругу")}),src)
        self.assertEqual(issue["fabula"],"О неоказании медпомощи супругу")

    def test_ukraine_citizen_no_marker(self):
        src="Прошу найти брата, гражданина Украины. Упоминаю СВО."
        raw=response("location_ukraine",src,{"relation":obj("brother","брата")},[obj("СВО","Упоминаю СВО")])
        issue=self.checked(raw,src)
        self.assertEqual(issue["fabula"],"Об установлении местонахождения брата")
        self.assertEqual(issue["markers"],[])

    def test_kursk_not_address(self):
        src=SEARCH+" Проживаю в Курской области."
        raw=response("search",SEARCH,SEARCH_FACTS,[obj("Курская обл.","Проживаю в Курской области.")])
        issue=self.checked(raw,src)
        self.assertNotIn("Курская обл.",[m["value"] for m in issue["markers"]])
        self.assertIn("СВО",[m["value"] for m in issue["markers"]])

    def test_generic_mandatory_marker(self):
        src="Сообщаю о возможном коррупционном преступлении: вымогательстве взятки."
        issue=self.checked(response("corruption",src),src)
        self.assertEqual(issue["fabula"],"О возможном коррупционном преступлении, КОРР")

    def test_unknown_topic(self):
        src="Прошу разъяснить порядок получения копии ответа."
        self.assertIsNone(self.checked(response("other",src),src)["fabula"])

    def test_multiple_issues(self):
        s2=" Супругу не предоставляют отпуск."
        raw=response("search",SEARCH,SEARCH_FACTS,SEARCH_MARKERS)
        raw["issues"]+=response("leave_denied",s2.strip(),{"relation":obj("husband","Супругу")})["issues"]
        issues,w=f.validate_response(raw,SEARCH+s2)
        self.assertEqual(len(issues),2)
        self.assertTrue(w)
        self.assertEqual(issues[1]["fabula"],"О непредоставлении отпуска супругу")

    def test_broken_structure(self):
        self.assertEqual(f.validate_response({"issues":[]},SEARCH)[0],[])
        self.assertEqual(f.validate_response({"issues":[{"category": []}]},SEARCH)[0],[])

    def test_death_relationship(self):
        src="После гибели супруга, я не получила ЕДВ и страховые выплаты по гибели."
        issue=self.checked(response("edv_insurance_death",src,{"relation":obj("husband","гибели супруга")}),src)
        self.assertEqual(issue["fabula"],"О неполучении ЕДВ и страховых по гибели супруга")
        self.assertTrue(any("получатель" in w.lower() for w in issue["warnings"]))

    def test_fake_quote_case(self):
        raw=response("search",SEARCH,dict(SEARCH_FACTS,name=obj("тестова Ивана Петровича","тестова Ивана Петровича")))
        self.assertIsNone(self.checked(raw,SEARCH)["facts"]["name"])


class InputsAndAPI(unittest.TestCase):
    def test_body_not_header_or_footer(self):
        txt="Фамилия: Ложный\nИмя: Автор\nТема обращения: ДД\nТекст обращения:\n"+SEARCH+"\nОфициальный сайт ГВСУ СК России\nСтр. 1 из 1"
        body,w=f.extract_body(txt)
        self.assertEqual(body,SEARCH)
        self.assertNotIn("Ложный",body)

    def test_no_body_if_form(self):
        with self.assertRaises(f.PilotError):
            f.extract_body("Фамилия: Ложный\nИмя: Автор",True)

    def test_multiline_body(self):
        body,w=f.extract_body("Текст обращения:\nПервый абзац.\nСтр. 1 из 2\nВторой абзац.")
        self.assertIn("Второй абзац.",body)
        self.assertNotIn("Стр.",body)

    def test_folder_only_appeal(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            (p/"Обращение.pdf").touch(); (p/"Приложение.pdf").touch(); (p/"word.docx").touch()
            self.assertEqual(f.choose_input(p).name,"Обращение.pdf")

    def test_folder_ambiguity(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td); (p/"a.pdf").touch(); (p/"b.pdf").touch()
            with self.assertRaises(f.PilotError): f.choose_input(p)
            self.assertEqual(f.choose_input(p,"b.pdf").name,"b.pdf")

    def test_real_pdf_text(self):
        p=f.ROOT/"examples"/"demo_bundle"/"Обращение.pdf"
        if not p.exists(): self.skipTest("Демонстрационный PDF не создан")
        src=f.read_source(p)
        self.assertIn("Тестова",src.body)
        self.assertNotIn("Авторов",src.body)
        self.assertEqual(src.methods,["text"])

    def test_long_text_rejected_before_api(self):
        with patch.object(f,"request_json") as req:
            with self.assertRaises(f.PilotError): f.infer("x"*3001)
            req.assert_not_called()

    def test_api_contract(self):
        raw=response("search",SEARCH,SEARCH_FACTS,SEARCH_MARKERS)
        with patch.object(f,"request_json",side_effect=[
          {"models":[{"name":f.MODEL}]},
          {"done":True,"done_reason":"stop","message":{"content":json.dumps(raw,ensure_ascii=False)},
           "prompt_eval_count":2000,"eval_count":200}]) as req:
            result,stats=f.infer(SEARCH)
            self.assertEqual(result,raw)
            self.assertEqual(req.call_args_list[0].args[0],"/api/tags")
            endpoint,payload,timeout=req.call_args_list[1].args
            self.assertEqual(endpoint,"/api/chat")
            self.assertEqual(payload["format"],f.response_schema())
            self.assertEqual(payload["options"]["num_ctx"],4096)
            self.assertFalse(payload["stream"])
            self.assertEqual(payload["keep_alive"],"0")
            self.assertEqual(f.BASE_URL,"http://127.0.0.1:11434")
            self.assertEqual(stats["generated_tokens"],200)

    def test_api_truncated(self):
        with patch.object(f,"request_json",side_effect=[
           {"models":[{"name":f.MODEL}]},{"done":True,"done_reason":"length"}]):
            with self.assertRaises(f.PilotError): f.infer(SEARCH)

    def test_no_model(self):
        with patch.object(f,"request_json",return_value={"models":[]}):
            with self.assertRaises(f.PilotError): f.infer(SEARCH)

    def test_output_isolated(self):
        raw=response("search",SEARCH,SEARCH_FACTS,SEARCH_MARKERS)
        with patch.object(f,"infer",return_value=(raw,{"wall_seconds":1})):
            report=f.analyze(f.SourceText(SEARCH,["txt"],[],None))
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            p=root/"letter.txt"; p.write_text(SEARCH,encoding="utf-8")
            out=f.write_report(report,p,root/"results")
            self.assertTrue((out/"review.json").exists())
            self.assertIn("ЧЕРНОВИК",(out/"fabula.txt").read_text())
            self.assertEqual(p.read_text(),SEARCH)
            self.assertTrue(report["review_required"])
            self.assertNotEqual(out,f.write_report(report,p,root/"results"))

if __name__=="__main__":
    unittest.main()
