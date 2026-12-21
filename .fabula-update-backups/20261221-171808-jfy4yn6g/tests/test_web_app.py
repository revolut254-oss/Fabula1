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

    def test_three_files_approve_and_export(self):
        bid=self.create()
        for name,n in (("legacy.pdf",1),("sk.pdf",4),("president.pdf",3)):
            self.assertEqual(self.upload(bid,name,make_pdf(n))[0],200)
        raw={"legacy.pdf":(LEGACY,1,["ocr"]),"sk.pdf":(WEB,4,["ocr","ocr"]),"president.pdf":(PRESIDENT,3,["ocr"])}
        with patch("pdf_to_xml.extract_pdf",side_effect=lambda path,**kw:raw[path.name]) as extract,patch("fabula.infer",side_effect=mock_infer):
            self.assertEqual(self.request("POST",f"/api/batches/{bid}/start",{})[0],200)
            state=self.await_finished(bid)
        self.assertEqual(extract.call_count,3)
        self.assertEqual([x["status"] for x in state["docs"]],["review"]*3)
        did=state["docs"][0]["id"]
        code,detail=self.request("GET",f"/api/batches/{bid}/docs/{did}")
        self.assertEqual(code,200);self.assertEqual(detail["draft"],EXPECTED);self.assertTrue(detail["body"])
        self.assertEqual(self.request("GET",f"/api/batches/{bid}/zip/approved")[0],400)
        self.assertEqual(self.request("POST",f"/api/batches/{bid}/docs/{did}/approve",{"annotation":"Проверенная тестовая фабула","checked":False})[0],400)
        code,out=self.request("POST",f"/api/batches/{bid}/docs/{did}/approve",{"annotation":"Проверенная тестовая фабула","checked":True})
        self.assertEqual(code,200,out);self.assertEqual(out["status"],"approved")
        code,data=self.request("GET",f"/api/batches/{bid}/zip/approved")
        self.assertEqual(code,200)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(len(z.namelist()),2)
            xml=ET.fromstring(z.read(next(n for n in z.namelist() if n.endswith(".xml"))))
            self.assertEqual(xml.find("document").get("annotation"),"Проверенная тестовая фабула")
        code,data=self.request("GET",f"/api/batches/{bid}/zip/draft")
        self.assertEqual(code,200)
        with zipfile.ZipFile(io.BytesIO(data)) as z:self.assertEqual(len(z.namelist()),6)
        self.assertEqual(self.request("GET",f"/api/batches/{bid}/docs/{did}/pdf")[0],200)
        # Reopening app preserves approval and allows revocation.
        restored=app.App(self.root/"batches")
        self.assertTrue(restored.detail(bid,did)["operator_approved"])
        self.assertEqual(self.request("POST",f"/api/batches/{bid}/docs/{did}/unapprove",{})[0],200)
        self.assertEqual(self.request("GET",f"/api/batches/{bid}/zip/approved")[0],400)
        self.assertEqual(self.request("POST",f"/api/batches/{bid}/delete",{})[0],200)

    def test_folders_and_attachments_model_failure(self):
        bid=self.create("folders")
        for name,n in (("001/Обращение.pdf",1),("001/Приложение.pdf",2),("002/Обращение.pdf",1)):
            self.assertEqual(self.upload(bid,name,make_pdf(n))[0],200)
        with patch("pdf_to_xml.extract_pdf",return_value=(LEGACY,1,["ocr"])) as extract,patch("fabula.infer",side_effect=fabula.PilotError("Ollama недоступна")):
            self.assertEqual(self.request("POST",f"/api/batches/{bid}/start",{})[0],200)
            state=self.await_finished(bid)
        self.assertEqual(extract.call_count,2);self.assertEqual([d["pages"] for d in state["docs"]],[3,1])
        self.assertEqual([d["status"] for d in state["docs"]],["review","review"])
        _,detail=self.request("GET",f"/api/batches/{bid}/docs/{state['docs'][0]['id']}")
        self.assertTrue(any("Ollama недоступна" in w for w in detail["warnings"]))
        self.assertFalse((self.root/"batches"/bid/"input").exists())

if __name__=="__main__":unittest.main()
