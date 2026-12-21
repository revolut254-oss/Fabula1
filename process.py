#!/usr/bin/env python3
"""Integrated offline pilot: recognize once, create draft PDF/XML and separate review."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import sys
import time
import zipfile

import fabula
import recovery
import pdf_to_xml as converter

VERSION = "1.0"
WEB_END = re.compile(r'^\s*Письмо\s+сгенерировано\s+автоматически', re.I | re.M)
LEGACY_END = re.compile(r'^\s*(?:Официальный\s+сайт\b|https?://(?:www\.)?gvsu\.gov\.ru/?\s*$|Стр\.\s*1\s+из\s+1\s*$)', re.I | re.M)
PAGE_FOOTER = re.compile(r'^\s*Стр\.\s*\d+\s+из\s+\d+\s*$', re.I | re.M)
PRES_STAMP = re.compile(r'^\s*Дата\s*:?\s*\d{2}\.\d{2}\.\d{4}\s+Время\s*:?\s*\d{2}:\d{2}',re.I)
PRES_STAMP_NUM = re.compile(r'^\s*(?:№|N[оoеe°º]?l?)\s*[ГгPРpр][РрСсCГA-Za-zА-Яа-яЁё]{1,6}\s*[-–—]\s*\d+',re.I)

@dataclass(frozen=True)
class Job:
    name: str
    main: Path
    attachments: tuple[Path, ...] = ()

@dataclass
class Body:
    text: str
    warnings: list[str]
    usable: bool

def visible_children(path: Path):
    return sorted((p for p in path.iterdir() if not p.name.startswith((".", "~$"))), key=converter.natural_key)

def plan_jobs(source: Path, mode: str) -> list[Job]:
    source = source.resolve()
    if source.is_file():
        if mode not in ("auto","files") or source.suffix.lower() != ".pdf":
            raise ValueError("Для отдельного файла требуется PDF.")
        return [Job(source.stem,source)]
    if not source.is_dir():
        raise ValueError("Входная папка или PDF не найдены.")
    entries = visible_children(source)
    dirs = [p for p in entries if p.is_dir()]
    files = [p for p in entries if p.is_file()]
    if not entries or len(entries)!=len(dirs)+len(files):
        raise ValueError("Пустая папка или неподдерживаемые объекты во входной папке.")
    if mode == "auto":
        if dirs and files:
            raise ValueError("В папке одновременно отдельные файлы и подпапки. Разделите их на разные партии.")
        if dirs:
            mode = "folders"
        elif any(p.name.casefold()=="обращение.pdf" for p in files):
            if all(p.suffix.lower()==".pdf" for p in files) and len(files)>1:
                raise ValueError("В папке несколько PDF, включая Обращение.pdf. Укажите --mode files для отдельных обращений или --mode bundle для одного комплекта с приложениями.")
            mode = "bundle"
        elif all(p.suffix.lower()==".pdf" for p in files):
            mode = "files"
        else:
            mode = "bundle"
    if mode == "files":
        if dirs or not files or any(p.suffix.lower()!=".pdf" for p in files):
            raise ValueError("Режим files: в папке должны быть только независимые PDF.")
        jobs = [Job(p.stem,p) for p in files]
    elif mode == "bundle":
        main,attachments=converter.folder_package(source)
        jobs=[Job(source.name,main,tuple(attachments))]
    elif mode=="folders":
        if files or not dirs:
            raise ValueError("Режим folders: в корневой папке должны быть только подпапки комплектов.")
        jobs=[]
        for folder in dirs:
            main,attachments=converter.folder_package(folder)
            jobs.append(Job(folder.name,main,tuple(attachments)))
    else:
        raise ValueError("Неизвестный режим входа.")
    names=[job.name.casefold() for job in jobs]
    if len(set(names)) != len(names):
        raise ValueError("Имена выходных комплектов совпадают. Переименуйте входные файлы.")
    for job in jobs:
        if job.name in (".","..") or Path(job.name).name!=job.name:
            raise ValueError("Недопустимое имя комплекта.")
    return jobs

def stop_rule(override: int | None):
    def stop(chunks: list[str], total: int) -> bool:
        if override is not None:
            return len(chunks)>=override
        layout=converter.identify_layout(chunks[0])
        if layout=="sk_web":
            return len(chunks)>=2 or bool(WEB_END.search(chunks[-1]))
        # For both single-page layouts, do not OCR internal attachments by default.
        return True
    return stop

def clean_president_page(page: str) -> str:
    lines=page.splitlines()
    for i,line in enumerate(lines):
        if i>=len(lines)-7 and PRES_STAMP.match(line) and any(PRES_STAMP_NUM.match(x) for x in lines[i+1:]):
            # Strip the receipt metadata, plus isolated punctuation/OCR specks
            # immediately above it, without removing any substantive sentence.
            end=i
            while end>0 and (not lines[end-1].strip() or re.fullmatch(r'[\W_\w]{1,2}', lines[end-1].strip())):
                end-=1
            return "\n".join(lines[:end])
    return page

def get_body(raw: str, layout: str, pages: int, manual_pages: int | None) -> Body:
    chunks=raw.split("\f")
    warnings=[]
    if manual_pages is not None:
        warnings.append(f"Границы текста указаны оператором: первые {manual_pages} страниц.")
    if layout=="sk_web":
        parts=[]
        started=False
        ended=False
        for chunk in chunks:
            for line in converter.strip_web_footer(chunk).splitlines():
                if started:
                    if WEB_END.match(line):
                        ended=True
                        break
                    parts.append(line)
                else:
                    label=converter.form_label(line,converter.WEB_LABELS,True)
                    if label and label[0]=="body":
                        started=True
                        parts.append(label[1])
            if ended:
                break
        while parts and converter.decorative_line(parts[0]):
            parts.pop(0)
        if not started:
            return Body("",warnings+["Не найден раздел «Обращение»."],False)
        if not ended and manual_pages is None and pages>1:
            return Body("",warnings+["Нет надёжного признака окончания web-формы. Не передаём потенциальное приложение модели; укажите границы --body-pages для одного документа."],False)
        text="\n".join(parts)
    else:
        first=chunks[0]
        match=fabula.BODY_RE.search(converter.label_shadow(first))
        if not match:
            return Body("",warnings+["Не распознан обязательный заголовок «Текст обращения»."],False)
        parts=[first[match.end():],*chunks[1:]]
        if layout=="president_admin":
            parts=[clean_president_page(part) for part in parts]
            if pages>len(chunks) and manual_pages is None:
                warnings.append("Использована только первая страница формы Управления Президента РФ; проверьте, нет ли продолжения самого обращения. Остальные страницы сохранены в PDF.")
            text="\n".join(parts)
        else:
            # Remove the printed mail footer before any subsequent attachments.
            ended=False
            body_parts=[]
            for part in parts:
                m=LEGACY_END.search(part)
                if m:
                    body_parts.append(part[:m.start()])
                    ended=True
                    break
                body_parts.append(PAGE_FOOTER.sub("",part))
            if pages>len(chunks) and not ended and manual_pages is None:
                return Body("",warnings+["Границы многостраничного обращения ГВСУ не подтверждены. Укажите --body-pages."],False)
            text="\n".join(body_parts)
    text=fabula.clean(text)
    if not text:
        return Body("",warnings+["Текст обращения пуст."],False)
    return Body(text,warnings,True)

def applicant_fields(raw: str) -> dict[str,str]:
    layout=converter.identify_layout(raw.split("\f",1)[0])
    if layout=="gvsu_web":
        # Parse only the applicant section, never a repeated label in the body.
        heading=fabula.BODY_RE.search(converter.label_shadow(raw.split("\f",1)[0]))
        if heading:
            raw=raw[:heading.start()]
    return converter.fields_from_text(raw)

def select_annotation(report: dict, original_topic: str) -> tuple[str, str, list[str]]:
    # Keep the existing pilot's rule against automatically combining multiple issues.
    # One verified candidate may be exported to a DRAFT XML, even if a reviewer
    # still needs to check missing facts or OCR. Never claim operator approval.
    issues=report.get("issues",[])
    if report.get("status") in ("error","skipped","needs_review") or len(issues)!=1:
        return original_topic,"original_topic" if original_topic else "empty",["Однозначная фабула не получена; annotation не заменено."]
    issue=issues[0]
    candidate=issue.get("fabula")
    if issue.get("category_blocked") or issue.get("category")=="other" or not isinstance(candidate,str) or not candidate.strip():
        return original_topic,"original_topic" if original_topic else "empty",["Нет однозначной фабулы; annotation не заменено."]
    return candidate.strip(),"draft_fabula",["В annotation помещена машинная фабула; возможны ошибки, рекомендуется сверка перед импортом."]

def save_json(path: Path, value: dict):
    # No overwrite of an existing completed run. Stage then replace inside that run.
    tmp=path.with_suffix(path.suffix+".tmp")
    with tmp.open("w",encoding="utf-8") as f:
        json.dump(value,f,ensure_ascii=False,indent=2)
        f.write("\n")
    tmp.replace(path)

def process_job(job: Job, args, profile: dict, run: Path, *, progress=None, capture_body=False) -> dict:
    start=time.perf_counter()
    if args.body_pages is not None:
        import pymupdf
        with pymupdf.open(job.main) as doc:
            if args.body_pages>len(doc):
                raise ValueError("--body-pages больше числа страниц PDF.")
    if progress: progress("ocr")
    print("  Распознавание PDF...",flush=True)
    raw,total,methods=converter.extract_pdf(job.main,executable=args.tesseract,language=args.lang,dpi=args.dpi,psm=args.psm,stop_after=stop_rule(args.body_pages))
    fields=applicant_fields(raw)
    if not fields.get("surname") or not fields.get("given_name"):
        raise ValueError("Фамилия или имя заявителя не распознаны.")
    original_topic=fields.get("topic","")
    layout=fields["form_type"]
    body=get_body(raw,layout,total,args.body_pages)
    warnings=list(body.warnings)
    if "ocr" in methods:
        warnings.append("Цитаты проверяются относительно OCR-текста, а не оригинального изображения.")
    report={"status":"skipped","review_required":True,"warnings":warnings,"issues":[]}
    if args.no_fabula:
        report["warnings"].append("Генерация фабулы отключена оператором.")
    elif not body.usable:
        report["warnings"].append("Фабула не сформирована: границы или содержание текста не подтверждены.")
    else:
        if progress: progress("fabula")
        print(f"  Фабула: {len(body.text)} символов → {args.model}...",flush=True)
        try:
            src=fabula.SourceText(body=body.text,methods=methods,warnings=warnings,pages=total)
            report=(recovery.analyze if capture_body else fabula.analyze)(src,model=args.model,ctx=args.ctx,timeout=args.timeout,keep_alive=args.keep_alive)
        except fabula.PilotError as exc:
            report={"status":"error","review_required":True,"warnings":warnings+[str(exc)],"issues":[]}
        except Exception as exc:
            # Unexpected model/validation errors must not generate a fabricated
            # annotation or stop the other documents. Do not log model payloads.
            report={"status":"error","review_required":True,"warnings":warnings+[f"Ошибка анализа ({type(exc).__name__}); проверьте локальный модуль фабулы."],"issues":[]}
    if capture_body:
        annotation,annotation_source,annotation_warnings=recovery.choose(report,original_topic,body.text,body.usable and not args.no_fabula)
        report["warnings"]=[w for w in report["warnings"] if not w.startswith("Несколько вопросов:")]
    else:
        annotation,annotation_source,annotation_warnings=select_annotation(report,original_topic)
    if annotation:
        fields["topic"]=annotation
    else:
        fields.pop("topic",None)
    if progress: progress("assembly")
    print("  Сборка PDF, штамп и XML...",flush=True)
    path,conversion_warnings=converter.convert(job.main,run/"packages",args,profile,attachments=list(job.attachments),package_name=job.name,prepared=(raw,total,methods,fields),review_out=run/"review")
    review_path=run/"review"/f"{job.name}.review.json"
    review=json.loads(review_path.read_text(encoding="utf-8"))
    # Diagnostics are outside the PDF/XML package and not part of the archive.
    review.update({"pipeline_version":VERSION,"status":"draft","review_required":True,
                   "original_topic":original_topic,"annotation_source":annotation_source,"annotation":annotation,
                   "recognized_pages":len(raw.split("\f")),"fabula":report,
                   "warnings":conversion_warnings+annotation_warnings})
    if capture_body:
        review["body"] = body.text
        review["body_usable"] = body.usable
    save_json(review_path,review)
    (run/"review"/f"{job.name}.fabula.txt").write_text(fabula.draft_text(report),encoding="utf-8")
    print(f"  Готово: {path.parent.name}; {review['pages']} стр.; annotation: {annotation_source}",flush=True)
    return {"name":job.name,"status":"draft","format":layout,"pages":review["pages"],
            "fabula_status":report["status"],"annotation_source":annotation_source,"review_required":True,
            "seconds":round(time.perf_counter()-start,2),"package":str(path.parent.relative_to(run)),
            "review":str(review_path.relative_to(run))}

def archive_packages(run: Path, results: list[dict], count: int) -> Path | None:
    completed=[x for x in results if x["status"]=="draft"]
    if not completed:
        return None
    target=run/("draft_packages.zip" if len(completed)==count else "draft_packages_PARTIAL.zip")
    temporary=target.with_suffix('.zip.tmp')
    with zipfile.ZipFile(temporary,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        for record in completed:
            folder=run/record["package"]
            payload=sorted(folder.iterdir(),key=converter.natural_key)
            if len(payload)!=2 or not (folder/"passport.xml").is_file() or sum(p.suffix.lower()==".pdf" for p in payload)!=1:
                raise RuntimeError("Нарушена структура выходного комплекта.")
            for file in payload:
                z.write(file,f"{folder.name}/{file.name}")
    with zipfile.ZipFile(temporary) as z:
        if z.testzip() is not None or len(z.namelist())!=len(completed)*2:
            raise RuntimeError("Не пройдена проверка ZIP-архива.")
    temporary.replace(target)
    return target

def main(argv: list[str] | None=None) -> int:
    p=argparse.ArgumentParser(description="Единая локальная обработка обращений: PDF + XML + черновик фабулы")
    p.add_argument("input",type=Path,help="PDF, папка из независимых PDF, комплект или папка из комплектов")
    p.add_argument("--out",type=Path,default=None,help="Новая папка результата; существующие не перезаписываются")
    p.add_argument("--mode",choices=("auto","files","bundle","folders"),default="auto")
    p.add_argument("--profile",type=Path)
    p.add_argument("--tesseract",default="tesseract")
    p.add_argument("--lang",default="rus+eng")
    p.add_argument("--dpi",type=int,choices=(200,300,400),default=300)
    p.add_argument("--psm",type=int,default=6)
    p.add_argument("--soffice")
    p.add_argument("--no-stamp",action="store_true")
    p.add_argument("--no-fabula",action="store_true",help="Только конвертация, без обращения к модели")
    p.add_argument("--model",choices=fabula.MODELS,default=fabula.MODEL)
    p.add_argument("--ctx",type=int,choices=tuple(fabula.MAX_INPUT_CHARS),default=4096)
    p.add_argument("--timeout",type=int,default=240)
    p.add_argument("--keep-alive",choices=("0","5m"),default="0",help="0 освобождает память после каждого документа; 5m оставляет модель загруженной")
    p.add_argument("--body-pages",type=int,choices=range(1,31),metavar="1..30",help="Первые N страниц именно текста обращения (только для одного входного документа, не приложения)")
    p.add_argument("--no-zip",action="store_true")
    args=p.parse_args(argv)
    args.text=None
    args.no_review=False
    try:
        if args.timeout<1:
            raise ValueError("--timeout должен быть положительным.")
        jobs=plan_jobs(args.input,args.mode)
        profile=converter.read_profile(args.profile)
        if args.body_pages is not None and len(jobs)!=1:
            raise ValueError("--body-pages допускается только для одного обращения.")
        if len(jobs)>1 and (profile.get("registration",{}).get("number") or profile.get("document",{}).get("idnumber") or profile.get("document",{}).get("UID") or profile.get("header",{}).get("msg_id")):
            raise ValueError("Нельзя применять одни и те же подтверждённые идентификаторы ко всей партии.")
        fabula.read_rules()
        run=(args.out or Path("results")/datetime.now().strftime("%Y%m%d_%H%M%S_%f")).resolve()
        source=args.input.resolve()
        if source.is_dir() and (run==source or source in run.parents):
            raise ValueError("Папка результата должна находиться вне входной папки.")
        run.mkdir(parents=True,exist_ok=False,mode=0o700)
        (run/"packages").mkdir(mode=0o700)
        (run/"review").mkdir(mode=0o700)
    except (OSError,ValueError,fabula.PilotError) as exc:
        print(f"Ошибка запуска: {exc}",file=sys.stderr)
        return 2
    results=[]
    print(f"Обращений: {len(jobs)}. Последовательная локальная обработка.",flush=True)
    for i,job in enumerate(jobs,1):
        print(f"[{i}/{len(jobs)}] {job.name}; приложений: {len(job.attachments)}",flush=True)
        try:
            record=process_job(job,args,profile,run)
        except Exception as exc:
            # All paths belong to this fresh run. Do not retain a half-created package.
            shutil.rmtree(run/"packages"/job.name,ignore_errors=True)
            record={"name":job.name,"status":"error","error":str(exc)}
            print(f"  Ошибка: {exc}",file=sys.stderr,flush=True)
        results.append(record)
        save_json(run/"summary.json",{"version":VERSION,"status":"draft_not_for_automatic_import","total":len(jobs),"processed":len(results),"results":results})
    completed=sum(x["status"]=="draft" for x in results)
    drafted=sum(x.get("annotation_source")=="draft_fabula" for x in results)
    archive=None
    archive_error=None
    if not args.no_zip:
        try:
            archive=archive_packages(run,results,len(jobs))
        except Exception as exc:
            archive_error=str(exc)
            print(f"Ошибка создания архива: {exc}",file=sys.stderr)
    save_json(run/"summary.json",{"version":VERSION,"status":"draft_not_for_automatic_import","total":len(jobs),"processed":len(results),"completed":completed,"fabula_in_xml":drafted,"archive":archive.name if archive else None,"archive_error":archive_error,"results":results})
    print(f"\nКомплектов: {completed}/{len(jobs)}; черновых фабул в XML: {drafted}/{len(jobs)}. Все результаты требуют проверки.",flush=True)
    print(f"Результат: {run}",flush=True)
    if archive:
        print(f"Архив черновиков: {archive}",flush=True)
    if completed!=len(jobs) or archive_error:
        return 2
    if drafted!=len(jobs) and not args.no_fabula:
        return 3
    return 0

if __name__=="__main__":
    raise SystemExit(main())
