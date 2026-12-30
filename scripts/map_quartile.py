from datetime import datetime
import json
import os
import pandas as pd
from supabase import Client, create_client

# นำเข้าฟังก์ชันจัดการโฟลเดอร์และตั้งชื่อไฟล์ตามมาตรฐานใหม่
from file_organizer import get_base_dir, get_formatted_filename, get_target_dir

# กำหนด Path ให้รองรับทั้ง Python Script และ .exe ตามมาตรฐานเดียวกับโมดูลอื่น
BASE_DIR = get_base_dir()
CONFIG_PATH = os.path.join(BASE_DIR, "config", "settings.json")


def load_config():
    if not os.path.exists(CONFIG_PATH):
        raise FileNotFoundError(f"Config file not found at: {CONFIG_PATH}")
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


config = load_config()
SUPABASE_URL = (config.get("supabase_url") or "").strip().rstrip("/")
SUPABASE_KEY = (config.get("supabase_key") or "").strip()

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

RAW_DIR = os.path.join(BASE_DIR, "data", "yearly_raw")
PROCESSED_DIR = os.path.join(BASE_DIR, "data", "processed")

METRIC_COLS = [
    "CiteScore",
    "CiteScore Percentile",
    "Scopus Quartile",
    "Publisher",
    "Subject Area",
    "Rank",
]

NUMERIC_METRIC_COLS = {"CiteScore", "CiteScore Percentile"}


def _is_empty(val):
    if val is None or pd.isna(val):
        return True
    s = str(val).strip().lower()
    return s in ("", "none", "nan", "n/a", "no quartile")


def _clean_issn(val):
    if val is None or pd.isna(val):
        return ""
    text = str(val).strip().upper()
    for sep in [" ", ",", "/"]:
        if sep in text:
            text = text.split(sep)[0].strip()
            break
    cleaned = text.replace("-", "").replace(" ", "")
    return cleaned[:8] if len(cleaned) >= 8 else ""


def _clean_source_id(val):
    if val is None or pd.isna(val):
        return ""
    text = str(val).replace("SCOPUS_ID:", "").strip()
    if not text or text.lower() == "nan":
        return ""
    if text.endswith(".0"):
        text = text[:-2]
    return text


def _sanitize_metric_value(col, val):
    if _is_empty(val):
        return None
    if col in NUMERIC_METRIC_COLS:
        num = pd.to_numeric(val, errors="coerce")
        if pd.isna(num):
            return None
        return float(num)
    return str(val).strip()


def _ensure_object_columns(df, cols):
    out = df.copy()
    for col in cols:
        if col not in out.columns:
            out[col] = pd.Series([None] * len(out), index=out.index, dtype="object")
        elif str(out[col].dtype) != "object":
            out[col] = out[col].astype("object")
    return out


def _coalesce_columns(df, source_df, cols):
    """เติมค่าจาก source_df เฉพาะช่องที่ว่างใน df โดยไม่สร้างคอลัมน์ _x / _y ซ้ำและไม่ชน dtype"""
    out = _ensure_object_columns(df, cols)
    src_obj = _ensure_object_columns(source_df, cols)

    for col in cols:
        if col not in src_obj.columns:
            continue
        for idx in out.index:
            cur = out.at[idx, col]
            cand = _sanitize_metric_value(col, src_obj.at[idx, col])
            if _is_empty(cur) and cand is not None:
                out.at[idx, col] = cand
            elif not _is_empty(cur) and col in NUMERIC_METRIC_COLS:
                cur_num = pd.to_numeric(cur, errors="coerce")
                out.at[idx, col] = None if pd.isna(cur_num) else float(cur_num)
    return out


def _fetch_all_journal_metrics(page_size=1000):
    all_rows = []
    offset = 0
    while True:
        response = (
            supabase.table("journal_metrics")
            .select("*")
            .range(offset, offset + page_size - 1)
            .execute()
        )
        rows = response.data or []
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < page_size:
            break
        offset += page_size
    return all_rows


def fetch_journal_metrics_from_supabase(log_callback=print):
    """ดึงข้อมูล CiteScore, Percentile, Quartile, Publisher, Subject Area จาก Supabase แบบแบ่งหน้า"""
    try:
        data = _fetch_all_journal_metrics()
        if data:
            log_callback(f"Successfully fetched {len(data)} rows from Supabase.")
            return pd.DataFrame(data)
    except Exception as e:
        log_callback(f"Error fetching metrics from Supabase: {e}")
    return pd.DataFrame()


def apply_quartile_mapping(df, log_callback=print):
    """จับคู่และเติมค่า Metric จาก Supabase ลงใน DataFrame โดยไม่สร้างคอลัมน์ซ้ำ"""
    if df is None or df.empty:
        return df

    metrics_df = fetch_journal_metrics_from_supabase(log_callback)
    if metrics_df.empty:
        log_callback("Warning: No journal metrics found from Supabase.")
        return df

    out = df.copy()
    out.columns = [str(c).strip() for c in out.columns]
    metrics_df.columns = [str(c).strip() for c in metrics_df.columns]

    # เรียงให้ Metric Year ล่าสุดอยู่ท้ายสุดเพื่อใช้ค่าล่าสุดเป็นหลัก
    if "Metric Year" in metrics_df.columns:
        metrics_df = metrics_df.copy()
        metrics_df["_yr_sort"] = pd.to_numeric(
            metrics_df["Metric Year"], errors="coerce"
        ).fillna(0)
        metrics_df = metrics_df.sort_values(
            by="_yr_sort", ascending=True, kind="mergesort"
        )

    # สร้าง lookup map ตาม ISSN_clean, Source ID และ Source title
    by_issn = {}
    by_source_id = {}
    by_title = {}

    db_issn_col = next(
        (c for c in metrics_df.columns if c.lower() in ["issn_clean", "issn"]),
        None,
    )
    db_sid_col = next(
        (
            c
            for c in metrics_df.columns
            if c.lower() in ["source id", "source_id", "scopus_id"]
        ),
        None,
    )
    db_title_col = (
        "Source title" if "Source title" in metrics_df.columns else None
    )

    for _, row in metrics_df.iterrows():
        if db_issn_col:
            issn_key = _clean_issn(row.get(db_issn_col))
            if issn_key:
                by_issn[issn_key] = row
        if db_sid_col:
            sid_key = _clean_source_id(row.get(db_sid_col))
            if sid_key:
                by_source_id[sid_key] = row
        if db_title_col:
            title_key = str(row.get(db_title_col) or "").strip().lower()
            if title_key:
                by_title[title_key] = row

    pub_issn_col = next(
        (
            c
            for c in out.columns
            if c.lower() in ["issn", "prism:issn", "issn_clean"]
        ),
        None,
    )
    pub_sid_col = next(
        (
            c
            for c in out.columns
            if c.lower() in ["source id", "source_id", "scopus_id"]
        ),
        None,
    )
    pub_title_col = (
        "Source title" if "Source title" in out.columns else None
    )

    out = _ensure_object_columns(out, METRIC_COLS)

    matched_rows = []
    matched_count = 0

    for _, row in out.iterrows():
        metric_row = None

        if pub_issn_col:
            raw_issn = str(row.get(pub_issn_col) or "")
            for part in raw_issn.replace(",", " ").split():
                key = _clean_issn(part)
                if key and key in by_issn:
                    metric_row = by_issn[key]
                    break

        if metric_row is None and pub_sid_col:
            sid_key = _clean_source_id(row.get(pub_sid_col))
            if sid_key and sid_key in by_source_id:
                metric_row = by_source_id[sid_key]

        if metric_row is None and pub_title_col:
            t_key = str(row.get(pub_title_col) or "").strip().lower()
            if t_key and t_key in by_title:
                metric_row = by_title[t_key]

        if metric_row is not None:
            matched_count += 1
            matched_rows.append(
                {
                    col: _sanitize_metric_value(col, metric_row.get(col))
                    for col in METRIC_COLS
                }
            )
        else:
            matched_rows.append({col: None for col in METRIC_COLS})

    source_df = pd.DataFrame(matched_rows, index=out.index)
    out = _coalesce_columns(out, source_df, METRIC_COLS)
    out.drop(columns=["Clean_Title"], inplace=True, errors="ignore")

    log_callback(
        f"Mapping with Supabase metrics completed ({matched_count}/{len(out)} matched)."
    )
    return out


def map_quartile_for_file(file_path, log_callback=print):
    log_callback(f"Processing file: {file_path}")

    try:
        df = pd.read_excel(file_path)
    except Exception as e:
        log_callback(
            f"Error reading excel: {e}. Make sure the file is closed in Excel."
        )
        return

    if df.empty:
        log_callback("File is empty.")
        return

    target_year = str(datetime.now().year)
    if "Year" in df.columns and not df["Year"].dropna().empty:
        try:
            target_year = str(int(float(str(df["Year"].dropna().iloc[0])[:4])))
        except Exception:
            pass
    else:
        basename = os.path.basename(file_path)
        for p in basename.split("_"):
            if p.isdigit() and len(p) == 4:
                target_year = p
                break

    df_mapped = apply_quartile_mapping(df, log_callback)

    sub_dir = get_target_dir("processed", target_year)
    new_filename = f"scopus_mapped_{target_year}.xlsx"
    processed_path = os.path.join(sub_dir, new_filename)

    try:
        if os.path.exists(processed_path):
            df_old = pd.read_excel(processed_path)
            log_callback(
                f"Found existing processed file for year {target_year}"
                f" ({len(df_old)} records). Merging new data..."
            )

            df_mapped_obj = _ensure_object_columns(df_mapped, METRIC_COLS)
            df_old_obj = _ensure_object_columns(df_old, METRIC_COLS)

            # ให้ข้อมูลที่เพิ่ง map อยู่ด้านบนก่อน deduplicate เพื่อให้ได้ค่า Metric ล่าสุด
            df_combined = pd.concat([df_mapped_obj, df_old_obj], ignore_index=True)

            if "EID" in df_combined.columns:
                df_combined = df_combined.drop_duplicates(
                    subset=["EID"], keep="first"
                )

            df_mapped = df_combined
            log_callback(
                "Merged successfully. Total records after deduplication/append:"
                f" {len(df_mapped)}"
            )

        df_mapped.to_excel(processed_path, index=False)
        log_callback(
            f"SUCCESS: Mapped file updated and saved to {processed_path}\n"
        )

    except PermissionError:
        log_callback(
            f"PermissionError: Please close the file {processed_path} in Excel"
            " before running.\n"
        )


def run_mapping_pipeline(log_callback=print):
    log_callback("Processing mapping from Supabase...")

    if not os.path.exists(RAW_DIR):
        log_callback(f"Raw directory not found: {RAW_DIR}")
        return

    files_found = []
    for root, dirs, files in os.walk(RAW_DIR):
        for file in files:
            if file.endswith(".xlsx") and not file.startswith("~$"):
                files_found.append(os.path.join(root, file))

    if not files_found:
        log_callback(
            f"No Excel files found in raw directory structure: {RAW_DIR}"
        )
        return

    for file_path in files_found:
        map_quartile_for_file(file_path, log_callback)


if __name__ == "__main__":
    run_mapping_pipeline(print)