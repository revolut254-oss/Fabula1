import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

import pymupdf
import fabula
import process
from test_fabula import SEARCH, SEARCH_FACTS, SEARCH_MARKERS, response
from test_new_forms import WEB1, WEB2, PRES
from test_converter import SAMPLE

# Invented data and established synthetic benchmark text only.
LEGACY = SAMPLE.split("Текст обращения:")[0]+"Текст обращения: "+SEARCH+"\nОфициальный сайт ГВСУ СК России\nСтр. 1 из 1"
WEB = WEB1+"\f"+WEB2.split("Прошу рассмотреть вопрос.")[0]+SEARCH+"\nПисьмо сгенерировано автоматически."
PRESIDENT=PRES.split("Текст обращения:")[0]+"Текст обращения: "+SEARCH+"\nДата 01.01.2026 Время 10:30 .\nNol PCK-123456-26/"
EXPECTED="О розыске супруга – в/сл по контракту в/ч 00001, ФИО: Тестова Ивана Петровича, 01.02.1980 г.р., СВО"

def pdf(path,n):
    with pymupdf.open() as doc:
        for i in range(n):
            doc.new_page()
        doc.save(path)

def mock_infer(text,*args,**kwargs):
    if text!=SEARCH:
        raise AssertionError("Unexpected content passed to model")
    return response("search",SEARCH,SEARCH_FACTS,SEARCH_MARKERS),{"wall_seconds":0.0}

class PipelineTests(unittest.TestCase):
    def test_three_formats_one_pipeline(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            src=root/"input"
            src.mkdir()
            docs={"legacy.pdf":(LEGACY,1,["ocr"]),
                  "president.pdf":(PRESIDENT,3,["ocr"]),
                  "web.pdf":(WEB,4,["ocr","ocr"])}
            for name,(_,n,_) in docs.items():
                pdf(src/name,n)
            output=root/"result"
            with patch("pdf_to_xml.extract_pdf",side_effect=lambda path,**kw:docs[path.name]) as extract,patch("fabula.infer",side_effect=mock_infer) as infer:
                code=process.main([str(src),"--out",str(output)])
            self.assertEqual(code,0)
            self.assertEqual(extract.call_count,3)
            self.assertEqual(infer.call_count,3)
            summary=json.loads((output/"summary.json").read_text())
            self.assertEqual(summary["completed"],3)
            self.assertEqual(summary["fabula_in_xml"],3)
            for name,(_,n,_) in docs.items():
                stem=Path(name).stem
                package=output/"packages"/stem
                self.assertEqual(set(p.name for p in package.iterdir()),{name,"passport.xml"})
                tree=ET.parse(package/"passport.xml")
                self.assertEqual(tree.find("document").get("annotation"),EXPECTED)
                self.assertEqual(tree.find("document").get("pages"),str(n))
                with pymupdf.open(package/name) as doc:
                    self.assertEqual(len(doc),n)
                    self.assertIn(f"Состав: {n}",doc[0].get_text())
                review=json.loads((output/"review"/f"{stem}.review.json").read_text())
                self.assertTrue(review["review_required"])
            with zipfile.ZipFile(output/"draft_packages.zip") as z:
                self.assertEqual(len(z.namelist()),6)
                self.assertTrue(all(x.endswith((".xml",".pdf")) for x in z.namelist()))

    def test_model_failure_leaves_draft_xml_and_continues(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            source=root/"input"
            source.mkdir()
            for name in ("1.pdf","2.pdf"):
                pdf(source/name,1)
            out=root/"result"
            with patch("pdf_to_xml.extract_pdf",return_value=(LEGACY,1,["ocr"])),patch("fabula.infer",side_effect=[fabula.PilotError("Ollama недоступна."),mock_infer(SEARCH)]):
                code=process.main([str(source),"--out",str(out),"--no-stamp"])
            self.assertEqual(code,3)
            summary=json.loads((out/"summary.json").read_text())
            self.assertEqual(summary["completed"],2)
            self.assertEqual(summary["fabula_in_xml"],1)
            xml=ET.parse(out/"packages"/"1"/"passport.xml")
            self.assertEqual(xml.find("document").get("annotation"),"A & B <проверка>")
            report=json.loads((out/"review"/"1.review.json").read_text())
            self.assertEqual(report["fabula"]["status"],"error")
            self.assertEqual(report["annotation_source"],"original_topic")
            self.assertTrue((out/"draft_packages.zip").is_file())

    def test_long_body_preserves_xml_without_calling_api(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            source=root/"long.pdf"
            pdf(source,1)
            out=root/"result"
            long=LEGACY.replace(SEARCH,SEARCH+" "+"Сведения. "*400)
            with patch("pdf_to_xml.extract_pdf",return_value=(long,1,["ocr"])),patch("fabula.request_json") as api:
                code=process.main([str(source),"--out",str(out),"--no-stamp"])
            self.assertEqual(code,3)
            api.assert_not_called()
            self.assertTrue((out/"packages"/"long"/"passport.xml").exists())

    def test_multiple_candidates_not_merged(self):
        issue={"category":"search","category_blocked":False,"fabula":EXPECTED}
        result=process.select_annotation({"status":"draft","issues":[issue,issue]},"Исходная тема")
        self.assertEqual(result[:2],("Исходная тема","original_topic"))

    def test_bundle_attachments_not_recognized(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            bundle=root/"incoming"/"001"
            bundle.mkdir(parents=True)
            main=bundle/"Обращение.pdf"
            pdf(main,1)
            pdf(bundle/"Приложение.pdf",2)
            out=root/"result"
            with patch("pdf_to_xml.extract_pdf",return_value=(LEGACY,1,["ocr"])) as extract,patch("fabula.infer",side_effect=mock_infer):
                code=process.main([str(bundle.parent),"--out",str(out),"--mode","folders"])
            self.assertEqual(code,0)
            self.assertEqual(extract.call_count,1)
            self.assertEqual(extract.call_args.args[0],main.resolve())
            self.assertEqual(ET.parse(out/"packages"/"001"/"passport.xml").find("document").get("pages"),"3")

    def test_no_body_if_ambiguous_continuation(self):
        body=process.get_body(WEB.split("Письмо сгенерировано")[0],"sk_web",4,None)
        self.assertFalse(body.usable)
        self.assertFalse(process.get_body(LEGACY.split("Официальный сайт")[0],"gvsu_web",3,None).usable)
        self.assertTrue(process.get_body(LEGACY.split("Официальный сайт")[0],"gvsu_web",3,1).usable)

    def test_legacy_contacts_never_from_body(self):
        raw="Фамилия: Тестов\nИмя: Иван\nТекст обращения: "+SEARCH+"\nАдрес электронной почты: body@example.org"
        self.assertNotIn("email",process.applicant_fields(raw))

    def test_stop_rules_and_model_body(self):
        self.assertTrue(process.stop_rule(None)([PRESIDENT],3))
        self.assertFalse(process.stop_rule(None)([WEB1],4))
        self.assertTrue(process.stop_rule(None)(WEB.split("\f"),4))
        self.assertTrue(process.stop_rule(None)([LEGACY],4))
        self.assertFalse(process.stop_rule(2)([PRESIDENT],3))
        self.assertTrue(process.stop_rule(2)([PRESIDENT,SEARCH],3))
        for raw,layout,n in [(WEB,"sk_web",4),(PRESIDENT,"president_admin",3),(LEGACY,"gvsu_web",1)]:
            self.assertEqual(process.get_body(raw,layout,n,None).text,SEARCH)

    def test_ambiguous_auto_input_and_explicit_modes(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            pdf(root/"Обращение.pdf",1)
            pdf(root/"another.pdf",1)
            with self.assertRaises(ValueError):
                process.plan_jobs(root,"auto")
            self.assertEqual(len(process.plan_jobs(root,"files")),2)
            self.assertEqual(len(process.plan_jobs(root,"bundle")[0].attachments),1)

    def test_failed_conversion_partial_archive_excludes_failed(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            src=root/"input"
            src.mkdir()
            for name in ("1.pdf","2.pdf"):
                pdf(src/name,1)
            out=root/"result"
            with patch("pdf_to_xml.extract_pdf",side_effect=[ValueError("test error"),(LEGACY,1,["ocr"])]),patch("fabula.infer",side_effect=mock_infer):
                code=process.main([str(src),"--out",str(out)])
            self.assertEqual(code,2)
            self.assertFalse((out/"packages"/"1").exists())
            with zipfile.ZipFile(out/"draft_packages_PARTIAL.zip") as z:
                self.assertEqual(set(z.namelist()),{"2/2.pdf","2/passport.xml"})

if __name__=="__main__":
    unittest.main()
