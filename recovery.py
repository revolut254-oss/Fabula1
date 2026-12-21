"""Web batch recovery. No unverified generated prose is exported."""
import re
import fabula

REQUEST=re.compile(r'\b(?:прошу|просим|обжалую|жалу[юе]сь|требую|обращаюсь с просьбой|убедительно просим)\b',re.I)
CONTACT=re.compile(r'@|(?:\+?7|8)(?:[\s()\-]*\d){10}\b|паспорт\w*\s*(?:серии|№|\d)|почтовый адрес|электронн\w+ почт|^https?://',re.I)
LIMIT=850

def chunks(text,limit):
    left=fabula.clean(text)
    while len(left)>limit:
        cuts=[m.end() for m in re.finditer(r'[.!?]\s+(?=[А-ЯЁA-Z])',left[:limit+1]) if limit//3<m.end()<=limit]
        pos=cuts[-1] if cuts else left.rfind(" ",0,limit+1)
        if pos<1:pos=limit
        yield left[:pos].strip()
        left=left[pos:].strip()
    if left:yield left

def analyze(source,**options):
    limit=fabula.MAX_INPUT_CHARS[options["ctx"]]
    if len(source.body)<=limit:
        return fabula.analyze(source,**options)
    parts=list(chunks(source.body,limit))
    report=dict(status="draft",issues=[],warnings=list(source.warnings),segments=len(parts),
                body_chars=len(source.body),stats=[],review_required=True)
    report["warnings"].append(f"Длинное обращение разделено на {len(parts)} частей. Сведения из разных частей не объединялись.")
    for i,part in enumerate(parts,1):
        try:
            src=fabula.SourceText(body=part,methods=source.methods,warnings=[],pages=source.pages)
            out=fabula.analyze(src,**options)
        except Exception as exc:
            report["warnings"].append(f"Часть {i} не обработана моделью ({type(exc).__name__}).")
            report["status"]="needs_review"
            if i==1 and isinstance(exc,fabula.PilotError) and any(x in str(exc) for x in ("недоступна","не установлена","не найдены")):
                report["warnings"].append(str(exc))
                break
            continue
        report["stats"].append(out.get("stats",{}))
        report["warnings"].extend(out.get("warnings",[]))
        if out.get("status")!="draft":report["status"]="needs_review"
        for issue in out.get("issues",[]):
            issue["segment"]=i
            report["issues"].append(issue)
    if not report["stats"]:report["status"]="error"
    return report

def excerpts(body,quotes):
    # Return complete source sentences only. Never truncate a negation or append model text.
    found=[]
    for sentence in fabula.sentences(body):
        if not 16<=len(sentence)<=360 or CONTACT.search(sentence):continue
        if not re.search(r'[А-Яа-яЁё]{4}',sentence):continue
        ask=REQUEST.search(sentence)
        if ask and len(sentence[ask.end():].strip(" .:!?"))<9:continue
        overlap=any(len(q)>=15 and (q in sentence or sentence in q) for q in quotes)
        if ask or overlap:
            found.append((0 if ask and overlap else 1 if ask else 2,sentence))
    return list(dict.fromkeys(s for _,s in sorted(found,key=lambda x:x[0])))

def choose(report,topic,body,enabled=True):
    fallback=(topic,"original_topic") if topic else ("","empty")
    if not enabled or not body or report.get("status")=="skipped":
        return fallback[0],fallback[1],["Анализ текста отключён или границы обращения не определены."]
    if report.get("status")=="error" and topic:
        return topic,"original_topic",["Анализ не завершён. Сохранена исходная тема."]
    issues=report.get("issues",[])
    multi=len(issues)>1 or bool(report.get("segments")) or any(w.startswith(("Несколько вопросов","Вопрос ")) for w in report.get("warnings",[]))
    verified=[]; rejected=[]; reasons=[]
    partial=report.get("status")!="draft" or any(w.startswith("Вопрос ") for w in report.get("warnings",[]))
    for item in issues:
        q=fabula.clean(item.get("category_quote") or "")
        cat=item.get("category")
        if (item.get("category_blocked",True) or not item.get("fabula") or
            cat not in fabula.RULES["categories"] or not fabula.valid_quote(body,q)
            or fabula.category_problem(cat,q,body)):
            if q and fabula.valid_quote(body,q):rejected.append(q)
            partial=True
            continue
        text=item["fabula"]
        if multi:
            # With more than one subject, use only facts in this issue's own evidence.
            if body.count(q)!=1 or len(fabula.sentences(q))>1 or len(fabula.possessive_matches(q))>1 or any(
                other is not item and other.get("category_quote")==q and other.get("category")!=cat
                for other in issues):
                rejected.append(q);partial=True;continue
            local={**item,"facts":dict(item["facts"]),"markers":list(item["markers"])}
            for key,fact in local["facts"].items():
                if fact and not fabula.valid_quote(q,fact.get("quote")):
                    local["facts"][key]=None
                    reasons.append("Сведения за пределами цитаты вопроса исключены.")
            local["markers"]=[m for m in local["markers"] if fabula.valid_quote(q,m.get("quote"))]
            text=fabula.render(local)
        if text and text not in verified:verified.append(text)
    pieces=[];used=0;quoted=0
    def add(s):
        if len(" ".join(pieces+[s]))>LIMIT:return False
        pieces.append(s);return True
    for s in verified:
        if add(s if len(verified)==1 else f"{used+1}) {s}"):used+=1
        else:partial=True
    if not used or partial:
        for s in excerpts(body,rejected):
            if used and not any(len(q)>=15 and (q in s or s in q) for q in rejected):continue
            if add("Из обращения: «"+s+"»"):quoted+=1
            if quoted>=2:break
    if reasons:partial=True
    if not pieces:
        return fallback[0],fallback[1],["Нет проверенной формулировки или подходящей выдержки. Использована тема, если она есть."]
    if quoted:reasons.append("Выдержка скопирована из распознанного текста. Возможны ошибки OCR.")
    if partial:reasons.append("Часть вопросов не прошла проверку. Результат может быть неполным.")
    if used and quoted:kind="mixed"
    elif used:kind="partial_ai" if partial else "draft_fabula"
    else:kind="excerpt"
    return " ".join(pieces),kind,list(dict.fromkeys(reasons))
