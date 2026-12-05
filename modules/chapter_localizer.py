"""Chapter-scoped localization orchestration. OCR is panel-scoped; context and translation are chapter-scoped. Source panels are never modified."""
import base64, json, os, re, tempfile
from pathlib import Path

DEFAULT_VISION_MODEL = "meta-llama/llama-4-scout-17b-16e-instruct"
DEFAULT_TEXT_MODEL = "llama-3.3-70b-versatile"
MIME = {".jpg":"image/jpeg", ".jpeg":"image/jpeg", ".png":"image/png", ".webp":"image/webp"}

class LocalizationError(RuntimeError):
    pass

def _json_from_response(value):
    text = (value or "").strip()
    text = re.sub(r"^\x60{3}(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*\x60{3}$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        start, end = text.find("["), text.rfind("]")
    if start < 0 or end < start:
        raise LocalizationError("Model response did not contain JSON.")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise LocalizationError("Malformed model JSON.") from exc

def _atomic_json(path, payload):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2); stream.write("\n")
        os.replace(tmp, path)
    except Exception:
        try: os.unlink(tmp)
        except OSError: pass
        raise

def _client():
    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key: raise LocalizationError("GROQ_API_KEY is not configured.")
    try:
        from groq import Groq
    except ImportError as exc:
        raise LocalizationError("The groq package is required.") from exc
    return Groq(api_key=key)

def _chat_json(client, model, messages, tokens):
    response = client.chat.completions.create(
        model=model, messages=messages, max_tokens=tokens, temperature=0.1,
        response_format={"type":"json_object"})
    return _json_from_response(response.choices[0].message.content)

def extract_panel_text(client, path, index, language, model=DEFAULT_VISION_MODEL):
    path = Path(path); mime = MIME.get(path.suffix.lower())
    if not mime: raise LocalizationError("Unsupported panel image: " + str(path))
    with path.open("rb") as stream: data = base64.b64encode(stream.read()).decode("ascii")
    prefix = "P" + str(index + 1).zfill(3)
    prompt = (
        "Perform OCR and layout analysis. Source language: " + language +
        ". Read ALL visible text verbatim; do not translate or invent. Return JSON "
        "with a segments array. Each segment has id (" + prefix + "_T001 etc), "
        "source_text, text_type (dialogue|thought|narration|sfx|sign|other), "
        "bbox: x_pct, y_pct, w_pct, h_pct (tight box around original letters). "
        "Also provide layout_x_pct, layout_y_pct, layout_w_pct, layout_h_pct: "
        "the usable interior area for replacement English text (inside bubble/caption "
        "borders, excluding tails; for free SFX use the text area). All coordinates "
        "are numeric percentages 0-100 from top-left. Include visual_style, region_style, "
        "confidence (0-1). Include sound effects and "
        "story-relevant background text. Empty array if no legible text.")
    result = _chat_json(client, model, [{"role":"user","content":[
        {"type":"image_url","image_url":{"url":"data:"+mime+";base64,"+data}},
        {"type":"text","text":prompt}]}], 3000)
    if not isinstance(result.get("segments"), list):
        raise LocalizationError("OCR response has no segments array.")
    output = []
    for item in result["segments"]:
        if not isinstance(item, dict): continue
        source = str(item.get("source_text","")).strip()
        if not source: continue
        bbox = {}
        for key in ("x_pct","y_pct","w_pct","h_pct"):
            try: bbox[key] = float(item.get(key,0))
            except (TypeError,ValueError): bbox[key] = 0.0
        layout_bbox = {}
        for key, source_key in (("x_pct","layout_x_pct"),("y_pct","layout_y_pct"),
                                ("w_pct","layout_w_pct"),("h_pct","layout_h_pct")):
            try: layout_bbox[key] = float(item.get(source_key, bbox[key]))
            except (TypeError,ValueError): layout_bbox[key] = bbox[key]
        try: confidence = float(item.get("confidence",0.5))
        except (TypeError,ValueError): confidence = 0.5
        output.append({
            "id":str(item.get("id") or prefix+"_T"+str(len(output)+1).zfill(3)),
            "panel_index":index, "panel_path":str(path), "source_text":source,
            "text_type":str(item.get("text_type","other")).lower(),
            "bbox_pct":bbox, "layout_bbox_pct":layout_bbox,
            "visual_style":str(item.get("visual_style","")),
            "region_style":str(item.get("region_style","")),
            "confidence":max(0.0,min(1.0,confidence))})
    return output

def build_chapter_context(client, title, chapter, language, segments, model=DEFAULT_TEXT_MODEL):
    ordered = [{"id":s["id"],"panel":s["panel_index"]+1,
                "type":s["text_type"],"text":s["source_text"]} for s in segments]
    prompt = (
        "Analyze this complete ordered OCR transcript from one manhwa chapter. "
        "Source language: "+language+". Use only evidence; mark uncertainty. Return "
        "JSON with chapter_summary (string), characters (objects: source_name, "
        "preferred_english_name, relationship_or_role, voice_and_tone), glossary "
        "(objects: source_term, preferred_english, category, notes), continuity_notes "
        "(strings), uncertain_items (strings). Identify recurring names and terms. "
        "Do not translate dialogue yet.\nMANHWA: "+title+"\nCHAPTER: "+str(chapter)+
        "\nORDERED TRANSCRIPT:\n"+json.dumps(ordered,ensure_ascii=False))
    context = _chat_json(client,model,[{"role":"user","content":prompt}],5000)
    required = {"chapter_summary":str,"characters":list,"glossary":list,
                "continuity_notes":list,"uncertain_items":list}
    for key, kind in required.items():
        if not isinstance(context.get(key),kind):
            raise LocalizationError("Chapter context missing valid "+key+".")
    return context

def translate_chapter_segments(client, title, chapter, language, segments, context,
                               model=DEFAULT_TEXT_MODEL):
    ordered = [{"id":s["id"],"panel":s["panel_index"]+1,
                "type":s["text_type"],"source_text":s["source_text"]} for s in segments]
    prompt = (
        "You are a professional manhwa localization editor. Translate this entire "
        "chapter as one continuous story, not independent panels. Source: "+language+
        "; target: natural polished English. Treat summary, character voices, glossary "
        "and continuity notes as binding references. Preserve meaning, tone, humor, "
        "relationships and character voice. Adapt sound effects into expressive English "
        "SFX; translate story-relevant signs. Do not omit or invent dialogue. Keep IDs "
        "exactly unchanged. Return JSON with translations array; each item has id, "
        "translated_text, adaptation_note, confidence (0-1), needs_review (boolean). "
        "Mark uncertain text for review.\nMANHWA: "+title+"\nCHAPTER: "+str(chapter)+
        "\nCONTEXT:\n"+json.dumps(context,ensure_ascii=False)+
        "\nALL SOURCE SEGMENTS:\n"+json.dumps(ordered,ensure_ascii=False))
    result = _chat_json(client,model,[{"role":"user","content":prompt}],7000)
    items = result.get("translations")
    if not isinstance(items,list): raise LocalizationError("No translations array.")
    by_id = {str(x["id"]):x for x in items if isinstance(x,dict) and x.get("id")}
    missing = [s["id"] for s in segments if s["id"] not in by_id]
    if missing: raise LocalizationError("Translation omitted: "+", ".join(missing))
    output = []
    for segment in segments:
        item = by_id[segment["id"]]; translated = str(item.get("translated_text","")).strip()
        if not translated: raise LocalizationError("Empty translation for "+segment["id"])
        try: confidence = float(item.get("confidence",0.5))
        except (TypeError,ValueError): confidence = 0.5
        output.append({**segment,"translated_text":translated,
            "adaptation_note":str(item.get("adaptation_note","")),
            "translation_confidence":max(0.0,min(1.0,confidence)),
            "needs_review":bool(item.get("needs_review",False))})
    return output

def process_chapter(panel_paths, manhwa_title, chapter_number, language,
                    output_dir=None, vision_model=None, text_model=None):
    """OCR in reading order, then contextualize and translate the complete chapter."""
    if not panel_paths: raise LocalizationError("No panels supplied.")
    if output_dir is None:
        from modules.paths import chapter_panels_dir
        output_dir = chapter_panels_dir(manhwa_title,chapter_number)
    root = Path(output_dir)/"localization"
    cleaned, localized = root/"cleaned", root/"localized"
    cleaned.mkdir(parents=True,exist_ok=True); localized.mkdir(parents=True,exist_ok=True)
    client = _client()
    vision_model = vision_model or os.getenv("LOCALIZATION_VISION_MODEL",DEFAULT_VISION_MODEL)
    text_model = text_model or os.getenv("LOCALIZATION_TEXT_MODEL",DEFAULT_TEXT_MODEL)
    panels, segments = [], []
    for index, path in enumerate(panel_paths):
        if not Path(path).is_file(): raise LocalizationError("Missing panel: "+str(path))
        extracted = extract_panel_text(client,path,index,language,vision_model)
        panels.append({"panel_index":index,"source_path":str(path),
                       "segment_ids":[s["id"] for s in extracted]})
        segments.extend(extracted)
    segment_ids = [segment["id"] for segment in segments]
    if len(segment_ids) != len(set(segment_ids)):
        raise LocalizationError("OCR returned duplicate segment IDs in this chapter.")
    _atomic_json(root/"source_text.json",{
        "schema_version":1,"manhwa":manhwa_title,"chapter":int(chapter_number),
        "source_language":language,"panels":panels,"segments":segments})
    context = build_chapter_context(client,manhwa_title,chapter_number,
                                    language,segments,text_model)
    _atomic_json(root/"chapter_context.json",context)
    translations = translate_chapter_segments(client,manhwa_title,chapter_number,
                                                language,segments,context,text_model)
    review_ids = [s["id"] for s in translations
                  if s["needs_review"] or s["translation_confidence"]<0.65
                  or s["confidence"]<0.55]
    _atomic_json(root/"translations.json",{
        "schema_version":1,"manhwa":manhwa_title,"chapter":int(chapter_number),
        "source_language":language,"target_language":"en",
        "translations":translations,"review_required_ids":review_ids})
    return {"status":"review_required" if review_ids else "translated",
            "panel_count":len(panel_paths),"segment_count":len(segments),
            "review_required_ids":review_ids,"artifact_dir":str(root),
            "cleaned_dir":str(cleaned),"localized_dir":str(localized)}
