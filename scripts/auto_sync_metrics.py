from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time
import pandas as pd
import requests
from supabase import create_client


def get_base_dir() -> Path:
  """คืนค่าโฟลเดอร์หลักของโปรเจกต์ หรือโฟลเดอร์ที่ตั้งไฟล์ .exe เสมอ"""
  if getattr(sys, "frozen", False):
    return Path(sys.executable).resolve().parent
  return Path(__file__).resolve().parent.parent


def get_config_path() -> Path:
  """หา config/settings.json ข้าง .exe ก่อน แล้วค่อย fallback ไปที่โฟลเดอร์โปรเจกต์"""
  base_dir = get_base_dir()
  candidates = [
      base_dir / "config" / "settings.json",
      base_dir.parent / "config" / "settings.json",
  ]
  for path in candidates:
    if path.exists():
      return path
  return candidates[0]


CONFIG_PATH = get_config_path()


def load_config():
  config_path = get_config_path()
  if not config_path.exists():
    raise FileNotFoundError(f"Config file not found at: {config_path}")
  with open(config_path, "r", encoding="utf-8") as f:
    return json.load(f)


def clean_issn(value):
  if pd.isna(value):
    return ""
  text = str(value).strip().upper()
  if not text or text.lower() == "nan":
    return ""
  # ตัดเอาตัวแรกก่อนหากมีหลายตัวคั่นด้วย ช่องว่าง, คอมมา, หรือขีดทับ
  for sep in [" ", ",", "/"]:
    if sep in text:
      text = text.split(sep)[0].strip()
      break
  cleaned = text.replace("-", "").replace(" ", "")
  if len(cleaned) >= 8:
    return cleaned[:8]
  return ""


def clean_source_id(value):
  if pd.isna(value):
    return ""
  text = str(value).replace("SCOPUS_ID:", "").strip()
  if not text or text.lower() == "nan":
    return ""
  if text.endswith(".0"):
    text = text[:-2]
  return text


def percentile_to_quartile(p):
  try:
    val = float(p)
  except Exception:
    return ""
  if val >= 75:
    return "Q1"
  if val >= 50:
    return "Q2"
  if val >= 25:
    return "Q3"
  if val > 0:
    return "Q4"
  return ""  # ถ้าเป็น 0 หรือค่าว่าง ให้เว้นว่างไว้ ไม่บังคับเป็น Q4


def find_values_by_keys(obj, target_keys):
  results = []
  if isinstance(obj, dict):
    for k, v in obj.items():
      if k in target_keys and v not in [None, ""]:
        results.append(v)
      results.extend(find_values_by_keys(v, target_keys))
  elif isinstance(obj, list):
    for item in obj:
      results.extend(find_values_by_keys(item, target_keys))
  return results


def parse_scopus_entry(entry):
  """ฟังก์ชันแกะค่า CiteScore, Percentile, Publisher และ Subject Area แบบสะอาดและถูกต้อง"""
  citescore_val = 0.0
  percentile = 0.0
  subject_areas = []
  ranks_list = []
  publisher = ""

  def to_float(val):
    try:
      return float(val)
    except Exception:
      return 0.0

  # 1. ดึง Publisher จากคีย์ที่เป็นไปได้ทั้งหมด
  for pub_key in ["prism:publisher", "dc:publisher", "publisher"]:
    val = entry.get(pub_key)
    if val and str(val).strip() not in ["None", "nan", ""]:
      publisher = str(val).strip()
      break

  if not publisher:
    pub_candidates = find_values_by_keys(
        entry, ["publisher", "prism:publisher"]
    )
    for p in pub_candidates:
      if p and isinstance(p, str) and len(p.strip()) > 1:
        publisher = p.strip()
        break

  # 2. ค้นหา CiteScore และ Percentile
  cs_candidates = find_values_by_keys(
      entry, ["citeScore", "citescore", "citeScoreValue", "value"]
  )
  for val in cs_candidates:
    f_val = to_float(val)
    if f_val > 0:
      citescore_val = max(citescore_val, f_val)

  p_candidates = find_values_by_keys(
      entry, ["percentile", "citeScorePercentile", "citeScore-percentile"]
  )
  for val in p_candidates:
    f_val = to_float(val)
    if f_val > 0:
      percentile = max(percentile, f_val)

  # 3. แกะชื่อ Subject Area ให้เป็นข้อความอ่านง่าย
  def extract_subjects(obj):
    subjects = []
    if isinstance(obj, dict):
      if "$" in obj and isinstance(obj["$"], str):
        subjects.append(obj["$"].strip())
      for k, v in obj.items():
        if k.lower() in ["subjectarea", "subject-area", "subject"] and isinstance(
            v, str
        ):
          subjects.append(v.strip())
        subjects.extend(extract_subjects(v))
    elif isinstance(obj, list):
      for item in obj:
        subjects.extend(extract_subjects(item))
    return subjects

  raw_subjects = extract_subjects(entry)
  for s in raw_subjects:
    if s and s not in subject_areas and len(s) < 100:
      subject_areas.append(s)

  # 4. ค้นหา Rank
  rank_candidates = find_values_by_keys(entry, ["rank", "subjectRank"])
  for r in rank_candidates:
    if r and str(r).strip() not in ranks_list:
      ranks_list.append(str(r).strip())

  return publisher, citescore_val, percentile, subject_areas, ranks_list


def _extract_issns_from_files(files, log_callback=print):
  file_issns = set()
  valid_files = [
      str(p)
      for p in files
      if p and os.path.exists(p) and str(p).endswith(".xlsx") and not os.path.basename(p).startswith("~$")
  ]
  for path in valid_files:
    try:
      df_pub = pd.read_excel(path)
      df_pub.columns = [str(col).strip() for col in df_pub.columns]
      issn_col = None
      for col in df_pub.columns:
        if col.lower() in ["issn", "prism:issn", "issn_clean"]:
          issn_col = col
          break
      if not issn_col:
        continue
      for val in df_pub[issn_col].dropna():
        raw_str = str(val).strip()
        for comma_part in raw_str.split(","):
          for space_part in comma_part.split():
            cleaned = clean_issn(space_part)
            if cleaned:
              file_issns.add(cleaned)
    except Exception as e:
      log_callback(f"DEBUG: Failed to read ISSNs from {path}: {e}")
  return file_issns, valid_files


def fetch_metrics_map(supabase_url=None, supabase_key=None, log_callback=print):
  """ดึงข้อมูล journal_metrics ล่าสุดจาก Supabase เป็น dict keyed ด้วย ISSN_clean และ Source ID"""
  if not supabase_url or not supabase_key:
    config = load_config()
    supabase_url = config.get("supabase_url")
    supabase_key = config.get("supabase_key")

  metrics_map = {"by_issn": {}, "by_source_id": {}}
  if not supabase_url or not supabase_key:
    log_callback("WARNING: Missing Supabase credentials for fetch_metrics_map.")
    return metrics_map

  try:
    supabase = create_client(supabase_url, supabase_key)
    response = supabase.table("journal_metrics").select("*").execute()
    rows = response.data or []

    # เรียงให้ Metric Year ล่าสุดอยู่ท้ายสุดเพื่อทับค่าเก่าได้อย่างถูกต้อง
    rows.sort(key=lambda r: int(r.get("Metric Year") or 0))

    for row in rows:
      issn_clean = clean_issn(row.get("ISSN_clean") or row.get("ISSN"))
      source_id = clean_source_id(row.get("Source ID"))
      if issn_clean:
        metrics_map["by_issn"][issn_clean] = row
      if source_id:
        metrics_map["by_source_id"][source_id] = row

    log_callback(
        f"INFO: Loaded metrics lookup map ({len(metrics_map['by_issn'])} ISSNs,"
        f" {len(metrics_map['by_source_id'])} Source IDs)."
    )
  except Exception as e:
    log_callback(f"WARNING: Could not fetch metrics map from Supabase: {e}")

  return metrics_map


def enrich_publications_with_metrics(df, metrics_map=None, log_callback=print):
  """เติมค่า CiteScore, CiteScore Percentile และ Scopus Quartile ลงใน DataFrame ผลงาน"""
  if df is None or df.empty:
    return df

  if metrics_map is None:
    metrics_map = fetch_metrics_map(log_callback=log_callback)

  by_issn = metrics_map.get("by_issn", {})
  by_source_id = metrics_map.get("by_source_id", {})

  enriched = df.copy()
  enriched.columns = [str(c).strip() for c in enriched.columns]

  issn_col = next(
      (c for c in enriched.columns if c.lower() in ["issn", "prism:issn", "issn_clean"]),
      None,
  )
  source_id_col = next(
      (c for c in enriched.columns if c.lower() in ["source id", "source_id", "scopus_id"]),
      None,
  )

  target_cols = [
      "CiteScore",
      "CiteScore Percentile",
      "Scopus Quartile",
      "Publisher",
      "Subject Area",
  ]
  for col in target_cols:
    if col not in enriched.columns:
      enriched[col] = None

  matched_count = 0
  for idx, row in enriched.iterrows():
    metric_row = None

    if issn_col:
      raw_issn = str(row.get(issn_col) or "")
      for part in raw_issn.replace(",", " ").split():
        cleaned = clean_issn(part)
        if cleaned and cleaned in by_issn:
          metric_row = by_issn[cleaned]
          break

    if metric_row is None and source_id_col:
      sid = clean_source_id(row.get(source_id_col))
      if sid and sid in by_source_id:
        metric_row = by_source_id[sid]

    if not metric_row:
      continue

    matched_count += 1
    for col in target_cols:
      val = metric_row.get(col)
      current_val = enriched.at[idx, col]
      is_empty = (
          pd.isna(current_val)
          or str(current_val).strip() in ["", "None", "nan", "N/A"]
      )
      if is_empty and val not in [None, ""]:
        enriched.at[idx, col] = val

  log_callback(
      f"INFO: Enriched {matched_count}/{len(enriched)} publication rows with"
      " journal metrics."
  )
  return enriched


def download_and_sync_metrics(
    source_url=None,
    log_callback=print,
    pub_files=None,
    return_details=False,
):
  """ดึงข้อมูลเมตริกวารสารและซิงค์ตรงเข้า Supabase โดยรองรับรับรายชื่อไฟล์ต้นทางโดยตรง"""
  log_callback("INFO: Starting smart incremental metrics synchronization...")

  result = {
      "ok": False,
      "synced_count": 0,
      "new_issns_count": 0,
      "metrics_map": {"by_issn": {}, "by_source_id": {}},
  }

  config = load_config()
  api_key = config.get("api_key")
  supabase_url = config.get("supabase_url")
  supabase_key = config.get("supabase_key")

  if not api_key or api_key == "YOUR_SCOPUS_API_KEY_HERE":
    log_callback(
        "ERROR: Please provide a valid Scopus API Key in config/settings.json"
    )
    return result if return_details else False

  if not supabase_url or not supabase_key:
    log_callback(
        "ERROR: Supabase URL or Key not found in config/settings.json"
    )
    return result if return_details else False

  try:
    # 1. ใช้ไฟล์ที่ Pipeline ส่งมาโดยตรงก่อน หากไม่มีจึงสแกนโฟลเดอร์ (รวมโฟลเดอร์ย่อยรายปี)
    if pub_files:
      candidate_files = list(pub_files)
    else:
      data_dir = str(get_base_dir() / "data")
      search_dirs = [
          os.path.join(data_dir, "periodic_pulls"),
          os.path.join(data_dir, "processed"),
      ]
      candidate_files = []
      for d in search_dirs:
        if os.path.exists(d):
          for root, _, files in os.walk(d):
            for f in files:
              if f.endswith(".xlsx") and not f.startswith("~$"):
                candidate_files.append(os.path.join(root, f))

    file_issns, valid_files = _extract_issns_from_files(
        candidate_files, log_callback=log_callback
    )

    if not valid_files:
      log_callback(
          "WARNING: No publication files found. Please run 'Run Sync Pipeline'"
          " first."
      )
      return result if return_details else False

    log_callback(
        f"INFO: Found {len(file_issns)} unique clean ISSNs across"
        f" {len(valid_files)} publication file(s)."
    )

    # 2. เชื่อมต่อ Supabase เช็ก ISSN ที่มีอยู่แล้ว
    supabase = create_client(supabase_url, supabase_key)

    existing_issns = set()
    try:
      response = supabase.table("journal_metrics").select("ISSN_clean").execute()
      if response.data:
        existing_issns = {
            clean_issn(item["ISSN_clean"])
            for item in response.data
            if item.get("ISSN_clean")
        }
    except Exception as e:
      log_callback(f"DEBUG: Could not fetch existing ISSNs: {e}")

    new_issns = file_issns - existing_issns
    result["new_issns_count"] = len(new_issns)
    log_callback(
        f"INFO: Found {len(new_issns)} new ISSNs to fetch from Scopus API."
    )

    if not new_issns:
      log_callback(
          "SUCCESS: All journal metrics are already up to date! No new ISSNs to"
          " fetch."
      )
      result["ok"] = True
      result["metrics_map"] = fetch_metrics_map(
          supabase_url, supabase_key, log_callback=log_callback
      )
      return result if return_details else True

    headers = {"X-ELS-APIKey": api_key, "Accept": "application/json"}
    current_year = datetime.now().year
    records = []

    for idx, issn in enumerate(sorted(new_issns), 1):
      url = f"https://api.elsevier.com/content/serial/title/issn/{issn}"
      params = {"view": "CITESCORE"}

      try:
        res = requests.get(url, headers=headers, params=params, timeout=30)
        if res.status_code != 200:
          log_callback(
              f"DEBUG: ISSN {issn} returned status code {res.status_code}"
          )
          time.sleep(0.3)
          continue

        data = res.json()
        if isinstance(data, list):
          data = data[0] if data else {}

        meta_resp = data.get("serial-metadata-response", {})
        if isinstance(meta_resp, list):
          meta_resp = meta_resp[0] if meta_resp else {}

        entries = meta_resp.get("entry", [])
        if isinstance(entries, dict):
          entries = [entries]
        elif not isinstance(entries, list):
          entries = []

        if not entries:
          time.sleep(0.3)
          continue

        entry = entries[0]
        title = (
            entry.get("dc:title") or entry.get("prism:publicationName") or ""
        )

        source_id = clean_source_id(
            entry.get("dc:identifier") or entry.get("source-id") or ""
        )

        publisher, citescore_val, percentile, subject_areas, ranks_list = (
            parse_scopus_entry(entry)
        )

        percentile_int = int(round(percentile, 0)) if percentile > 0 else 0
        quartile = percentile_to_quartile(percentile_int)

        subject_str = "; ".join(subject_areas) if subject_areas else ""
        rank_str_combined = "; ".join(ranks_list) if ranks_list else ""

        records.append({
            "ISSN": issn,
            "ISSN_clean": issn,
            "Source title": str(title).strip(),
            "Source ID": str(source_id),
            "Publisher": publisher,
            "CiteScore": citescore_val if citescore_val > 0 else None,
            "CiteScore Percentile": (
                percentile_int if percentile_int > 0 else None
            ),
            "Scopus Quartile": quartile if quartile else None,
            "Subject Area": subject_str,
            "Rank": rank_str_combined,
            "Metric Year": current_year,
        })

        log_callback(
            f"SYNCED [{idx}/{len(new_issns)}]: ISSN: {issn} - {title} (CS:"
            f" {citescore_val}, Q: {quartile})"
        )
        time.sleep(0.3)
      except Exception as e:
        log_callback(f"DEBUG: Exception for ISSN {issn}: {e}")
        continue

    if records:
      seen_source_ids = set()
      unique_records = []
      for rec in records:
        s_id = rec["Source ID"]
        if s_id and s_id not in seen_source_ids:
          seen_source_ids.add(s_id)
          unique_records.append(rec)

      log_callback(
          f"INFO: Upserting {len(unique_records)} unique journal records into"
          " Supabase..."
      )
      batch_size = 500
      for i in range(0, len(unique_records), batch_size):
        batch = unique_records[i : i + batch_size]
        (
            supabase.table("journal_metrics")
            .upsert(batch, on_conflict="ISSN_clean,Metric Year")
            .execute()
        )

      result["synced_count"] = len(unique_records)
      log_callback(
          "SUCCESS: New journal metrics successfully synced with full details!"
      )
    else:
      log_callback("INFO: No new records fetched.")

    result["ok"] = True
    result["metrics_map"] = fetch_metrics_map(
        supabase_url, supabase_key, log_callback=log_callback
    )
    return result if return_details else True

  except Exception as e:
    log_callback(f"ERROR: Exception during incremental sync: {e}")
    return result if return_details else False


if __name__ == "__main__":
  download_and_sync_metrics(print)