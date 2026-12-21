#!/usr/bin/env python3
"""Fabula: local-only UI for the integrated PDF/XML/fabula pipeline."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unicodedata
from urllib.parse import urlparse, parse_qs, quote
from urllib.request import build_opener, ProxyHandler
import webbrowser
import xml.etree.ElementTree as ET
import zipfile

import process
import pdf_to_xml as converter
import fabula

ROOT=Path(__file__).resolve().parent
VERSION="1.0"
MAX_FILE=250*1024**2
MAX_BATCH=5*1024**3
MAX_FILES=3000
ALLOWED=converter.ATTACHMENT_EXTENSIONS
ID_RE=re.compile(r"[a-f0-9]{24}")
DOC_RE=re.compile(r"\d{4,6}")
STATIC={"":("index.html","text/html; charset=utf-8"),"style.css":("style.css","text/css; charset=utf-8"),"app.js":("app.js","application/javascript; charset=utf-8"),"emblem.svg":("emblem.svg","image/svg+xml")}
STAGES={"queued":"В очереди","ocr":"Распознавание","fabula":"Формирование фабулы","assembly":"Сборка PDF и XML","review":"На проверке","approved":"Подтверждено","error":"Ошибка"}
API_LIMIT=256*1024

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def safe_name(raw:str)->list[str]:
    if not isinstance(raw,str) or not raw or len(raw)>1024 or "\\" in raw or any(ord(x)<32 for x in raw):
        raise ValueError("Недопустимое имя файла.")
    parts=raw.split("/")
    if len(parts)>4 or any(not p or p in (".","..") or p.startswith((".", "~$")) or len(p.encode("utf-8"))>240 for p in parts):
        raise ValueError("Недопустимый путь во входной папке.")
    parts=[unicodedata.normalize("NFC",p) for p in parts]
    if Path(parts[-1]).suffix.lower() not in ALLOWED:
        raise ValueError("Неподдерживаемый тип файла: "+parts[-1])
    return parts

def public_state(state):
    return {k:copy.deepcopy(state[k]) for k in ("id","label","created","phase","mode","files","bytes","docs","message","settings") if k in state}

def read_json(path:Path):
    return json.loads(path.read_text(encoding="utf-8"))

class App:
    def __init__(self,data:Path):
        self.data=data.resolve()
        self.data.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.token=secrets.token_urlsafe(32)
        self.lock=threading.RLock()
        self.states={}
        self.workers={}
        self.health_cache={"checked":0,"model":False,"ocr":False,"word":False}
        for path in self.data.iterdir():
            if not ID_RE.fullmatch(path.name) or not path.is_dir() or path.is_symlink(): continue
            try:
                state=read_json(path/"state.json")
                if state["id"]!=path.name: continue
                if state["phase"] in ("running","uploading"):
                    state["phase"]="interrupted"
                    state["message"]="Предыдущий сеанс был прерван. Готовые комплекты сохранены; незавершённые документы выберите заново."
                    for doc in state.get("docs",[]):
                        if doc["status"] in ("queued","ocr","fabula","assembly"):
                            doc.update(status="error",error="Обработка прервана.")
                    self.save(state)
                self.states[path.name]=state
            except (OSError,ValueError,KeyError,TypeError):
                continue

    def path(self,bid):
        if not isinstance(bid,str) or not ID_RE.fullmatch(bid) or bid not in self.states:
            raise ValueError("Пакет не найден.")
        return self.data/bid

    def save(self,state):
        process.save_json(self.data/state["id"]/"state.json",state)

    def state(self,bid):
        self.path(bid)
        return self.states[bid]

    def doc(self,bid,did):
        if not DOC_RE.fullmatch(did): raise ValueError("Обращение не найдено.")
        state=self.state(bid)
        doc=next((x for x in state["docs"] if x["id"]==did),None)
        if doc is None: raise ValueError("Обращение не найдено.")
        return state,doc

    def create(self,payload):
        with self.lock:
            if any(s["phase"] in ("uploading","running") for s in self.states.values()):
                raise ValueError("Сначала завершите текущую загрузку/обработку или удалите незапущенный пакет.")
            mode=payload.get("mode","auto")
            if mode not in ("auto","files","bundle","folders"): raise ValueError("Неизвестный режим.")
            bid=secrets.token_hex(12)
            label=str(payload.get("label") or "Новый пакет").strip()[:100]
            settings={"no_fabula":payload.get("no_fabula") is True,"no_stamp":payload.get("no_stamp") is True,"keep_alive":"5m" if payload.get("keep_alive") is True else "0"}
            state={"id":bid,"label":label,"created":now(),"phase":"uploading","mode":mode,"files":0,"bytes":0,"docs":[],"message":"Загрузка исходных файлов на этот Mac","settings":settings}
            path=self.data/bid
            path.mkdir(mode=0o700)
            for name in ("input","packages","review"): (path/name).mkdir(mode=0o700)
            self.states[bid]=state
            self.save(state)
            return public_state(state)

    def upload(self,bid,raw_path,length,stream):
        parts=safe_name(raw_path)
        with self.lock:
            state=self.state(bid)
            if state["phase"]!="uploading": raise ValueError("Пакет уже запущен.")
            if length<=0 or length>MAX_FILE or state["bytes"]+length>MAX_BATCH or state["files"]>=MAX_FILES:
                raise ValueError("Превышен лимит файла или партии (250 МБ/файл, 5 ГБ/пакет, 3000 файлов).")
            base=self.path(bid)/"input"
            target=base.joinpath(*parts)
            if target.exists(): raise ValueError("Повторяющийся путь: "+parts[-1])
            target.parent.mkdir(parents=True,exist_ok=True)
            if shutil.disk_usage(base).free < length+64*1024**2: raise ValueError("Недостаточно места на диске.")
            tmp=target.with_name(".upload-"+secrets.token_hex(8))
            try:
                remaining=length
                with tmp.open("xb") as f:
                    while remaining:
                        chunk=stream.read(min(remaining,1024*1024))
                        if not chunk: raise ValueError("Загрузка прервана.")
                        f.write(chunk);remaining-=len(chunk)
                tmp.rename(target)
            finally:
                tmp.unlink(missing_ok=True)
            state["files"]+=1;state["bytes"]+=length
            self.save(state)
            return {"files":state["files"],"bytes":state["bytes"]}

    def start(self,bid):
        with self.lock:
            state=self.state(bid)
            if state["phase"]!="uploading": raise ValueError("Пакет уже запущен.")
            if not state["files"]: raise ValueError("Нет загруженных файлов.")
            try:
                jobs=process.plan_jobs(self.path(bid)/"input",state["mode"])
            except (ValueError,OSError) as exc:
                raise ValueError(str(exc)) from exc
            if len(jobs)==1 and jobs[0].name=="input" and state["mode"] in ("bundle","auto"):
                label=state["label"]
                if label not in (".","..") and not re.search(r"[\\/\x00-\x1f]",label) and not label.startswith("."):
                    jobs=[process.Job(label,jobs[0].main,jobs[0].attachments)]
            if len(jobs)>500: raise ValueError("В одном пакете допускается до 500 обращений.")
            # Keep original job name (for exported folder), use numeric ID in browser/API.
            state["docs"]=[{"id":f"{i:04d}","name":j.name,"filename":j.main.name,"attachments":len(j.attachments),"status":"queued","pages":None,"format":None,"annotation":"","error":""} for i,j in enumerate(jobs,1)]
            state["phase"]="running";state["message"]="Обработка запущена"
            self.save(state)
            t=threading.Thread(target=self.worker,args=(bid,jobs),name="fabula-"+bid,daemon=True)
            self.workers[bid]=t;t.start()
            return public_state(state)

    def worker(self,bid,jobs):
        with self.lock:
            state=self.state(bid);path=self.path(bid);settings=copy.deepcopy(state["settings"])
        args=SimpleNamespace(text=None,no_review=False,no_stamp=settings["no_stamp"],no_fabula=settings["no_fabula"],
            tesseract="tesseract",lang="rus+eng",dpi=300,psm=6,soffice=None,body_pages=None,
            model=fabula.MODEL,ctx=4096,timeout=240,keep_alive=settings["keep_alive"])
        for i,job in enumerate(jobs):
            def progress(stage):
                with self.lock:
                    doc=state["docs"][i];doc["status"]=stage
                    state["message"]=f"{i+1}/{len(jobs)} · {STAGES[stage]}";self.save(state)
            try:
                result=process.process_job(job,args,{},path,progress=progress,capture_body=True)
                review=read_json(path/"review"/(job.name+".review.json"))
                with self.lock:
                    doc=state["docs"][i]
                    doc.update(status="review",pages=result["pages"],format=result["format"],annotation=review.get("annotation",""),fabula_status=result.get("fabula_status"),annotation_source=result.get("annotation_source"),error="")
                    self.save(state)
            except Exception as exc:
                shutil.rmtree(path/"packages"/job.name,ignore_errors=True)
                with self.lock:
                    state["docs"][i].update(status="error",error=str(exc)[:1600])
                    self.save(state)
        # Input copies are temporary. Originals were never modified.
        shutil.rmtree(path/"input",ignore_errors=True)
        with self.lock:
            state["phase"]="finished"
            good=sum(d["status"]=="review" for d in state["docs"])
            state["message"]=f"Обработано {good} из {len(jobs)}. Проверьте фабулы и реквизиты."
            self.save(state)

    def detail(self,bid,did):
        with self.lock:
            _,doc=self.doc(bid,did)
            out=copy.deepcopy(doc)
            if doc["status"] not in ("review","approved"): return out
            review=read_json(self.path(bid)/"review"/(doc["name"]+".review.json"))
            model=review.get("fabula",{})
            candidates=[i["fabula"] for i in model.get("issues",[]) if i.get("fabula")]
            # Present separate candidates as an editable draft, never as operator approval.
            draft=review.get("operator_annotation") if doc["status"]=="approved" else None
            if draft is None:
                draft=review.get("annotation","") if review.get("annotation_source")=="draft_fabula" or review.get("operator_annotation") else "\n".join(candidates) or review.get("annotation","")
            out.update(draft=draft or "",body=review.get("body",""),body_usable=review.get("body_usable",False),
                       extracted=review.get("extracted",{}),candidates=candidates,original_topic=review.get("original_topic",""),
                       warnings=review.get("warnings",[])+model.get("warnings",[])+[w for issue in model.get("issues",[]) for w in issue.get("warnings",[])],
                       operator_approved=doc["status"]=="approved")
            return out

    def approve(self,bid,did,payload):
        annotation=payload.get("annotation")
        if payload.get("checked") is not True: raise ValueError("Подтвердите проверку текста и реквизитов по PDF.")
        if not isinstance(annotation,str) or not annotation.strip() or len(annotation)>10000: raise ValueError("Заполните фабулу (до 10 000 символов).")
        annotation=" ".join(annotation.split())
        if any(ord(c)<32 or 0xD800<=ord(c)<=0xDFFF or ord(c) in (0xFFFE,0xFFFF) for c in annotation): raise ValueError("Недопустимые символы.")
        with self.lock:
            state,doc=self.doc(bid,did)
            if doc["status"]!="review": raise ValueError("Документ должен находиться на проверке.")
            if state["phase"]=="running": raise ValueError("Дождитесь завершения обработки пакета.")
            path=self.path(bid)
            xml_path=path/"packages"/doc["name"]/"passport.xml"
            tree=ET.parse(xml_path)
            tree.find("document").set("annotation",annotation)
            tmp=xml_path.with_suffix(".xml.tmp")
            converter.write_xml(tree,tmp)
            ET.parse(tmp)
            tmp.replace(xml_path)
            rp=path/"review"/(doc["name"]+".review.json")
            review=read_json(rp)
            review.update(operator_annotation=annotation,operator_approved=True,operator_approved_at=now(),annotation=annotation,annotation_source="operator",review_required=False)
            process.save_json(rp,review)
            doc.update(status="approved",annotation=annotation,annotation_source="operator")
            self.save(state)
            return self.detail(bid,did)

    def unapprove(self,bid,did):
        with self.lock:
            state,doc=self.doc(bid,did)
            if doc["status"]!="approved":raise ValueError("Документ не подтверждён.")
            p=self.path(bid)/"review"/(doc["name"]+".review.json")
            review=read_json(p);review.update(operator_approved=False,review_required=True);process.save_json(p,review)
            doc["status"]="review";self.save(state)
            return self.detail(bid,did)

    def delete(self,bid):
        with self.lock:
            state=self.state(bid)
            if state["phase"]=="running":raise ValueError("Дождитесь окончания обработки.")
            path=self.path(bid);shutil.rmtree(path);del self.states[bid]
            return {"ok":True}

    def pdf(self,bid,did):
        with self.lock:
            _,doc=self.doc(bid,did)
            if doc["status"] not in ("review","approved"): raise ValueError("PDF ещё не готов.")
            return self.path(bid)/"packages"/doc["name"]/doc["filename"]

    def zip(self,bid,kind):
        if kind not in ("draft","approved"):raise ValueError("Неизвестный тип архива.")
        with self.lock:
            state=self.state(bid)
            if state["phase"]=="running":raise ValueError("Дождитесь обработки.")
            docs=[d for d in state["docs"] if d["status"] in (("approved",) if kind=="approved" else ("review","approved"))]
            if not docs:raise ValueError("Нет комплектов для экспорта.")
            fd,name=tempfile.mkstemp(prefix=".export-",suffix=".zip",dir=self.path(bid));os.close(fd);target=Path(name)
            try:
                with zipfile.ZipFile(target,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=3) as z:
                    for doc in docs:
                        folder=self.path(bid)/"packages"/doc["name"]
                        for file in (folder/doc["filename"],folder/"passport.xml"):
                            if not file.is_file():raise ValueError("Отсутствует выходной файл.")
                            z.write(file,f"{doc['name']}/{file.name}")
                with zipfile.ZipFile(target) as z:
                    if z.testzip() is not None or len(z.namelist())!=len(docs)*2:raise ValueError("Архив не прошёл проверку.")
                return target,("fabula_approved.zip" if kind=="approved" else "fabula_drafts.zip")
            except Exception:
                target.unlink(missing_ok=True);raise

    def health(self):
        with self.lock:
            if time.monotonic()-self.health_cache["checked"]<10:return copy.copy(self.health_cache)
        model=False;ocr=False;word=False
        try:fabula.check_model(fabula.MODEL);model=True
        except Exception:pass
        try:
            r=subprocess.run(["tesseract","--list-langs"],capture_output=True,timeout=4,check=True)
            ocr={"rus","eng"}.issubset(set(r.stdout.decode(errors="replace").splitlines()))
        except Exception:pass
        try:converter.locate_soffice();word=True
        except Exception:pass
        result={"checked":time.monotonic(),"model":model,"ocr":ocr,"word":word}
        with self.lock:self.health_cache=result
        return result

class Server(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=True
    def __init__(self,address,app):
        self.app=app
        super().__init__(address,Handler)

class Handler(BaseHTTPRequestHandler):
    server_version="Fabula/1.0"
    protocol_version="HTTP/1.0"
    def log_message(self,*args):pass # no document names or tokens in terminal logs

    @property
    def app(self):return self.server.app

    def authorized(self,query):
        return secrets.compare_digest(self.headers.get("X-Fabula-Token",""),self.app.token) or secrets.compare_digest(query.get("token",[""])[0],self.app.token)

    def safe_host(self):
        return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}",f"localhost:{self.server.server_port}")

    def send_headers(self,status,typ,length,extra=None):
        self.send_response(status);self.send_header("Content-Type",typ);self.send_header("Content-Length",str(length))
        self.send_header("Cache-Control","no-store");self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer");self.send_header("X-Frame-Options","DENY")
        self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for k,v in (extra or {}).items():self.send_header(k,v)
        self.end_headers()

    def json(self,status,value):
        b=json.dumps(value,ensure_ascii=False).encode("utf-8");self.send_headers(status,"application/json; charset=utf-8",len(b));self.wfile.write(b)

    def length(self,limit):
        try:n=int(self.headers.get("Content-Length","-1"))
        except ValueError:raise ValueError("Некорректная длина запроса.")
        if n<0 or n>limit or self.headers.get("Transfer-Encoding"):raise ValueError("Превышен размер запроса.")
        return n

    def data(self):
        n=self.length(API_LIMIT)
        if not n:return {}
        if self.headers.get("Content-Type","").split(";")[0]!="application/json":raise ValueError("Ожидается JSON.")
        result=json.loads(self.rfile.read(n))
        if not isinstance(result,dict):raise ValueError("Некорректный запрос.")
        return result

    def send_file(self,path,typ,name=None,inline=False):
        extra={}
        if name:extra["Content-Disposition"]=("inline" if inline else "attachment")+"; filename*=UTF-8''"+quote(name,safe="")
        with path.open("rb") as f:
            self.send_headers(200,typ,path.stat().st_size,extra)
            shutil.copyfileobj(f,self.wfile,1024*1024)

    def do_GET(self):
        url=urlparse(self.path);parts=url.path.strip("/").split("/");q=parse_qs(url.query)
        try:
            if not self.safe_host():return self.json(403,{"error":"Недопустимый адрес."})
            route=url.path.strip("/")
            if route=="health":return self.json(200,{"app":"fabula","version":VERSION})
            if route in STATIC:
                filename,typ=STATIC[route];p=ROOT/"web"/filename
                if route=="":
                    b=p.read_text(encoding="utf-8").replace("__FABULA_TOKEN__",self.app.token).encode("utf-8")
                    self.send_headers(200,typ,len(b));self.wfile.write(b);return
                return self.send_file(p,typ)
            if not self.authorized(q):return self.json(403,{"error":"Сеанс не подтверждён. Обновите страницу."})
            if route=="api/health":return self.json(200,self.app.health())
            if route=="api/batches":
                with self.app.lock: return self.json(200,{"batches":[public_state(s) for s in sorted(self.app.states.values(),key=lambda x:x["created"],reverse=True)]})
            if len(parts)>=3 and parts[:2]==["api","batches"]:
                bid=parts[2]
                if len(parts)==3:
                    with self.app.lock:return self.json(200,public_state(self.app.state(bid)))
                if len(parts)==5 and parts[3]=="docs":return self.json(200,self.app.detail(bid,parts[4]))
                if len(parts)==6 and parts[3]=="docs" and parts[5]=="pdf":
                    path=self.app.pdf(bid,parts[4]);return self.send_file(path,"application/pdf",path.name,True)
                if len(parts)==5 and parts[3]=="zip":
                    path,name=self.app.zip(bid,parts[4])
                    try:return self.send_file(path,"application/zip",name)
                    finally:path.unlink(missing_ok=True)
            return self.json(404,{"error":"Не найдено."})
        except (BrokenPipeError,ConnectionResetError):pass
        except (ValueError,OSError,KeyError) as exc:self.json(400,{"error":str(exc)[:2000]})
        except Exception:self.json(500,{"error":"Внутренняя ошибка приложения."})

    def do_POST(self):
        url=urlparse(self.path);parts=url.path.strip("/").split("/");q=parse_qs(url.query)
        try:
            expected={f"http://127.0.0.1:{self.server.server_port}",f"http://localhost:{self.server.server_port}"}
            origin=self.headers.get("Origin")
            if not self.safe_host() or (origin and origin not in expected) or not secrets.compare_digest(self.headers.get("X-Fabula-Token",""),self.app.token):
                return self.json(403,{"error":"Недопустимый сеанс."})
            if parts==["api","batches"]:return self.json(201,self.app.create(self.data()))
            if len(parts)>=3 and parts[:2]==["api","batches"]:
                bid=parts[2]
                if len(parts)==4:
                    if parts[3]=="files":
                        n=self.length(MAX_FILE)
                        self.connection.settimeout(120)
                        return self.json(200,self.app.upload(bid,q.get("path",[""])[0],n,self.rfile))
                    if parts[3]=="start":return self.json(200,self.app.start(bid))
                    if parts[3]=="delete":return self.json(200,self.app.delete(bid))
                if len(parts)==6 and parts[3]=="docs":
                    if parts[5]=="approve":return self.json(200,self.app.approve(bid,parts[4],self.data()))
                    if parts[5]=="unapprove":return self.json(200,self.app.unapprove(bid,parts[4]))
            return self.json(404,{"error":"Не найдено."})
        except (BrokenPipeError,ConnectionResetError):pass
        except (ValueError,OSError,KeyError) as exc:self.json(400,{"error":str(exc)[:2000]})
        except Exception:self.json(500,{"error":"Внутренняя ошибка приложения."})

def main():
    p=argparse.ArgumentParser(description="Фабула — локальный обработчик обращений")
    p.add_argument("--port",type=int,default=8765)
    p.add_argument("--data",type=Path,default=ROOT/"data")
    p.add_argument("--open",action="store_true")
    args=p.parse_args()
    # Avoid a second server modifying the same private data directory.
    import fcntl
    args.data.mkdir(parents=True,exist_ok=True,mode=0o700)
    lock=(args.data/".instance.lock").open("a+")
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        try:
            info=read_json(args.data/".server.json");port=int(info["port"])
            url=f"http://127.0.0.1:{port}/"
            response=json.loads(build_opener(ProxyHandler({})).open(url+"health",timeout=2).read())
            if response.get("app")=="fabula":
                if args.open:webbrowser.open(url)
                print("Фабула уже запущена: "+url);return
        except Exception:pass
        raise SystemExit("Фабула уже запущена. Закройте первый экземпляр.")
    app=App(args.data/"batches")
    try:server=Server(("127.0.0.1",args.port),app)
    except OSError:server=Server(("127.0.0.1",0),app)
    url=f"http://127.0.0.1:{server.server_port}/"
    process.save_json(args.data/".server.json",{"port":server.server_port})
    print("Фабула: "+url+"\nДля завершения нажмите Ctrl+C. Не закрывайте терминал во время обработки.",flush=True)
    if args.open: threading.Timer(.5,lambda:webbrowser.open(url)).start()
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        server.server_close();(args.data/".server.json").unlink(missing_ok=True);lock.close()

if __name__=="__main__":main()
