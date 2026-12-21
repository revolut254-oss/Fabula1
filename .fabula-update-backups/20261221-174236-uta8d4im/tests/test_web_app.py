"""Loopback HTTP integration; synthetic data, simulated Ollama."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote
import xml.etree.ElementTree as ET
import zipfile
import io

import pymupdf
import app
import fabula
from test_process import LEGACY, WEB, PRESIDENT, mock_infer, EXPECTED

def make_pdf(n=1):
    with pymupdf.open() as p:
        for i in range(n):p.new_page()
        return p.tobytes()

class WebAppTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.app=app.App(self.root/"batches")
        self.server=app.Server(("127.0.0.1",0),self.app)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

    def tearDown(self):
        for t in self.app.workers.values():t.join(10)
        self.server.shutdown();self.server.server_close()
        self.thread.join(3);self.temp.cleanup()

    def request(self,method,path,body=None,token=True,headers=None):
        h=dict(headers or {})
        if token:h["X-Fabula-Token"]=self.app.token
        if isinstance(body,dict):body=json.dumps(body).encode();h["Content-Type"]="application/json"
        with_connection=http.client.HTTPConnection("127.0.0.1",self.server.server_port,timeout=15)
        try:
            with_connection.request(method,path,body=body,headers=h)
            r=with_connection.getresponse();data=r.read()
            if "application/json" in r.getheader("Content-Type",""):data=json.loads(data)
            return r.status,data
        finally:with_connection.close()

    def create(self,mode="files",other=None):
        code,state=self.request("POST","/api/batches",{"label":"Тестовый пакет","mode":mode,**(other or {})})
        self.assertEqual(code,201,state);return state["id"]

    def upload(self,bid,name,pdf):
        return self.request("POST",f"/api/batches/{bid}/files?path="+quote(name,safe=""),pdf)

    def await_finished(self,bid):
        for _ in range(150):
            code,state=self.request("GET",f"/api/batches/{bid}")
            self.assertEqual(code,200)
            if state["phase"]=="finished":return state
            time.sleep(.04)
        self.fail("Batch did not finish")

    def test_auth_and_no_traversal(self):
        self.assertEqual(self.request("GET","/health",token=False)[0],200)
        code,html=self.request("GET","/",token=False)
        self.assertEqual(code,200)
        self.assertIn(self.app.token.encode(),html)
        self.assertEqual(self.request("GET","/api/batches",token=False)[0],403)
        self.assertEqual(self.request("POST","/api/batches",{},headers={"Origin":"http://example.test"})[0],403)
        self.assertEqual(self.request("GET","/health",headers={"Host":"example.test"})[0],403)
        bid=self.create()
        for name in("../escape.pdf","a/../../escape.pdf","/absolute.pdf","a\\escape.pdf","bad.exe"):
            self.assertEqual(self.upload(bid,name,make_pdf())[0],400,name)
        self.assertFalse((self.root/"escape.pdf").exists())
        self.assertEqual(self.request("POST",f"/api/batches/{bid}/delete",{})[0],200)

    def test_three_files_direct_export(self):
        bid=self.create()
        for name,n in (("legacy.pdf",1),("sk.pdf",4),("president.pdf",3)):
            self.assertEqual(self.upload(bid,name,make_pdf(n))[0],200)
        raw={"legacy.pdf":(LEGACY,1,["ocr"]),"sk.pdf":(WEB,4,["ocr","ocr"]),"president.pdf":(PRESIDENT,3,["ocr"])}
        with patch("pdf_to_xml.extract_pdf",side_effect=lambda path,**kw:raw[path.name]) as extract,patch("fabula.infer",side_effect=mock_infer):
            self.assertEqual(self.request("POST",f"/api/batches/{bid}/start",{})[0],200)
            state=self.await_finished(bid)
        self.assertEqual(extract.call_count,3)
        self.assertEqual([x["status"] for x in state["docs"]],["ready"]*3)
        did=state["docs"][0]["id"]
        code,detail=self.request("GET",f"/api/batches/{bid}/docs/{did}")
        self.assertEqual(code,200);self.assertEqual(detail["draft"],EXPECTED);self.assertTrue(detail["body"])
        self.assertEqual(detail["annotation_source"],"draft_fabula")
        self.assertEqual(self.request("POST",f"/api/batches/{bid}/docs/{did}/approve",{"annotation":"Не менять XML","checked":True})[0],404)
        code,data=self.request("GET",f"/api/batches/{bid}/zip/results")
        self.assertEqual(code,200)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(len(z.namelist()),6)
            for name in z.namelist():
                if name.endswith(".xml"):
                    xml=ET.fromstring(z.read(name))
                    self.assertEqual(xml.find("document").get("annotation"),EXPECTED)
        self.assertEqual(self.request("GET",f"/api/batches/{bid}/docs/{did}/pdf")[0],200)
        # Old on-disk status and previously operator-edited XML remain readable.
        stored=self.app.state(bid)
        folder=self.app.path(bid)/"packages"/stored["docs"][0]["name"]
        tree=ET.parse(folder/"passport.xml")
        tree.find("document").set("annotation","Старая ручная фабула")
        tree.write(folder/"passport.xml",encoding="utf-8")
        stored["docs"][0].update(status="approved",annotation="Старая ручная фабула",annotation_source="operator")
        self.app.save(stored)
        restored=app.App(self.root/"batches")
        d=restored.detail(bid,did)
        self.assertEqual(d["status"],"ready")
        self.assertEqual(d["annotation_source"],"operator")
        self.assertEqual(d["draft"],"Старая ручная фабула")
        target,_=restored.zip(bid,"results")
        with zipfile.ZipFile(target) as z:
            self.assertEqual(ET.fromstring(z.read(stored["docs"][0]["name"]+"/passport.xml")).find("document").get("annotation"),"Старая ручная фабула")
        target.unlink()
        self.assertEqual(self.request("POST",f"/api/batches/{bid}/delete",{})[0],200)

    def test_folders_and_attachments_model_failure(self):
        bid=self.create("folders")
        for name,n in (("001/Обращение.pdf",1),("001/Приложение.pdf",2),("002/Обращение.pdf",1)):
            self.assertEqual(self.upload(bid,name,make_pdf(n))[0],200)
        with patch("pdf_to_xml.extract_pdf",return_value=(LEGACY,1,["ocr"])) as extract,patch("fabula.infer",side_effect=fabula.PilotError("Ollama недоступна")):
            self.assertEqual(self.request("POST",f"/api/batches/{bid}/start",{})[0],200)
            state=self.await_finished(bid)
        self.assertEqual(extract.call_count,2);self.assertEqual([d["pages"] for d in state["docs"]],[3,1])
        self.assertEqual([d["status"] for d in state["docs"]],["ready","ready"])
        _,detail=self.request("GET",f"/api/batches/{bid}/docs/{state['docs'][0]['id']}")
        self.assertTrue(any("Ollama недоступна" in w for w in detail["warnings"]))
        self.assertEqual(detail["annotation_source"],"original_topic")
        self.assertEqual(detail["draft"],detail["original_topic"])
        code,data=self.request("GET",f"/api/batches/{bid}/zip/results")
        self.assertEqual(code,200)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(set(z.namelist()),{"001/Обращение.pdf","001/passport.xml","002/Обращение.pdf","002/passport.xml"})
            for name in ("001/passport.xml","002/passport.xml"):
                self.assertEqual(ET.fromstring(z.read(name)).find("document").get("annotation"),detail["original_topic"])
        self.assertFalse((self.root/"batches"/bid/"input").exists())

    def test_favicon_and_missing_source(self):
        for name in ("favicon.ico","favicon.png"):
            code,data=self.request("GET","/"+name,token=False)
            self.assertEqual(code,200)
            self.assertGreater(len(data),100)
        self.assertEqual(self.request("GET","/health",token=False)[1]["version"],"1.1")
        bid=self.create(other={"no_fabula":True})
        self.assertEqual(self.upload(bid,"test.pdf",make_pdf())[0],200)
        import process
        fields=process.applicant_fields(LEGACY)
        fields.pop("topic",None)
        with patch("pdf_to_xml.extract_pdf",return_value=(LEGACY,1,["ocr"])),patch("process.applicant_fields",return_value=fields):
            self.assertEqual(self.request("POST",f"/api/batches/{bid}/start",{})[0],200)
            state=self.await_finished(bid)
        self.assertEqual(state["docs"][0]["annotation_source"],"empty")
        self.assertEqual(state["docs"][0]["status"],"ready")
        code,data=self.request("GET",f"/api/batches/{bid}/zip/results")
        self.assertEqual(code,200)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertFalse(ET.fromstring(z.read("test/passport.xml")).find("document").get("annotation"))

    def test_partial_download(self):
        bid=self.create()
        for name in ("good.pdf","bad.pdf"):
            self.assertEqual(self.upload(bid,name,make_pdf())[0],200)
        with patch("pdf_to_xml.extract_pdf",side_effect=lambda path,**kw:(LEGACY if path.name=="good.pdf" else "",1,["ocr"])),patch("fabula.infer",side_effect=mock_infer):
            self.assertEqual(self.request("POST",f"/api/batches/{bid}/start",{})[0],200)
            state=self.await_finished(bid)
        self.assertEqual({d["status"] for d in state["docs"]},{"ready","error"})
        self.assertIn("Ошибки: 1",state["message"])
        path,name=self.app.zip(bid,"results")
        self.assertEqual(name,"fabula_results_PARTIAL.zip")
        with zipfile.ZipFile(path) as z:self.assertEqual(set(z.namelist()),{"good/good.pdf","good/passport.xml"})
        path.unlink()

if __name__=="__main__":unittest.main()
