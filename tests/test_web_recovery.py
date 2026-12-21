import unittest, tempfile, zipfile, io
from unittest.mock import patch
import xml.etree.ElementTree as ET
import fabula, recovery
from test_fabula import response, obj
import test_web_app as web

ONE="Супругу не предоставляют отпуск."
TWO="Прошу проверить отказ в выдаче копии ответа."
def raw():
    a=response("leave_denied",ONE,{"relation":obj("husband","Супругу")})
    a["issues"]+=response("captivity",TWO,{})["issues"]
    return a
def analyze(r,text):
    with patch("fabula.infer",return_value=(r,{})):
        src=fabula.SourceText(body=text,methods=["text"],warnings=[],pages=1)
        return recovery.analyze(src,ctx=4096)

class RecoveryTests(unittest.TestCase):
    def test_partial(self):
        text=ONE+" "+TWO
        report=analyze(raw(),text)
        self.assertEqual(report["status"],"needs_review")
        a,k,w=recovery.choose(report,"",text)
        self.assertEqual(k,"mixed")
        self.assertIn("непредоставлении отпуска",a)
        self.assertIn(TWO,a)
        self.assertNotIn("плен",a)
    def test_two_valid(self):
        t="Моему брату не предоставляют отпуск."
        r=raw()
        r["issues"][1]=response("leave_denied",t,{"relation":obj("brother","брату")})["issues"][0]
        body=ONE+" "+t
        a,k,w=recovery.choose(analyze(r,body),"",body)
        self.assertIn("супругу",a)
        self.assertIn("брату",a)
        self.assertEqual(k,"draft_fabula")
    def test_unknown(self):
        a,k,w=recovery.choose(analyze(response("other",TWO,{}),TWO),"",TWO)
        self.assertEqual(k,"excerpt")
        self.assertIn(TWO,a)
    def test_no_invented_quote(self):
        a,k,w=recovery.choose(analyze(response("other",TWO,{}),"Здравствуйте."),"Тема","Здравствуйте.")
        self.assertEqual((a,k),("Тема","original_topic"))
    def test_no_contacts(self):
        body="Прошу ответить на test@example.org."
        self.assertEqual(recovery.choose({"status":"error"},"",body)[1],"empty")
    def test_disabled(self):
        self.assertEqual(recovery.choose({"status":"skipped"},"",TWO)[1],"empty")
    def test_long_last_request(self):
        body="Дополнительные сведения. "*160+TWO
        parts=list(recovery.chunks(body,3000))
        self.assertGreater(len(parts),1)
        self.assertTrue(all(len(p)<=3000 for p in parts))
        self.assertEqual(" ".join(parts),body)
        report=analyze(response("other",TWO,{}),body)
        self.assertIn(TWO,recovery.choose(report,"",body)[0])
    def test_duplicate(self):
        r=raw();r["issues"]=[r["issues"][0]]*2
        a,k,w=recovery.choose(analyze(r,ONE),"",ONE)
        self.assertEqual(a.count("отпуска"),1)

class EndToEnd(unittest.TestCase):
    def test_download(self):
        case=web.WebAppTests()
        case.setUp()
        try:
            bid=case.create()
            case.upload(bid,"test.pdf",web.make_pdf())
            body=ONE+" "+TWO
            text=web.LEGACY.split("Текст обращения:")[0]+"Текст обращения: "+body
            with patch("pdf_to_xml.extract_pdf",return_value=(text,1,["text"])),patch("fabula.infer",return_value=(raw(),{})):
                self.assertEqual(case.request("POST",f"/api/batches/{bid}/start",{})[0],200)
                state=case.await_finished(bid)
            d=state["docs"][0]
            self.assertEqual(d["annotation_source"],"mixed")
            code,data=case.request("GET",f"/api/batches/{bid}/zip/results")
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                annotation=ET.fromstring(z.read("test/passport.xml")).find("document").get("annotation")
                self.assertEqual(annotation,d["annotation"])
                self.assertIn(TWO,annotation)
        finally:case.tearDown()
