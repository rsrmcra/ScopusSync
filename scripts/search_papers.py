from pathlib import Path
import sys
import pandas as pd


# ชื่อคอลัมน์จริงตามไฟล์ Excel ที่ Split ผู้วิจัยและ Mapping Metric แล้ว
COL_TITLE = "Title"
COL_YEAR = "Year"
COL_SOURCE = "Source title"
COL_AUTHORS_AFFIL = "Authors with affiliations"
COL_DOC_TYPE = "Document Type"
COL_EID = "EID"
COL_CITESCORE = "CiteScore"
COL_PERCENTILE = "CiteScore Percentile"
COL_QUARTILE = "Scopus Quartile"

REQUIRED_COLUMNS = [
    COL_TITLE,
    COL_YEAR,
    COL_SOURCE,
    COL_AUTHORS_AFFIL,
    COL_DOC_TYPE,
    COL_EID,
    COL_CITESCORE,
    COL_PERCENTILE,
    COL_QUARTILE,
]


def get_base_dir() -> Path:
  """คืนค่าโฟลเดอร์หลักของโปรเจกต์/โฟลเดอร์ข้าง .exe เสมอ"""
  if getattr(sys, "frozen", False):
    return Path(sys.executable).resolve().parent
  return Path(__file__).resolve().parent.parent


def resolve_excel_file(excel_path: str | Path | None = None) -> Path:
  """หาไฟล์ Excel ที่ต้องการค้นหา หากไม่ระบุจะเลือกไฟล์ล่าสุดใน data/split_cumulative_yearly"""
  if excel_path:
    p = Path(excel_path)
    if p.exists():
      return p
    raise FileNotFoundError(f"Excel file not found: {p}")

  base_dir = get_base_dir()
  split_dir = base_dir / "data" / "split_cumulative_yearly"

  if not split_dir.exists():
    raise FileNotFoundError(f"Directory not found: {split_dir}")

  excel_files = [
      f
      for f in split_dir.rglob("*.xlsx")
      if not f.name.startswith("~$")  # ข้ามไฟล์ชั่วคราวของ Excel
  ]
  if not excel_files:
    raise FileNotFoundError(f"No .xlsx files found in directory: {split_dir}")

  # เลือกไฟล์ที่แก้ไขล่าสุด
  return max(excel_files, key=lambda f: f.stat().st_mtime)


def _first_non_empty(series: pd.Series, default: str = "N/A") -> str:
  """ดึงค่าแรกที่ไม่ใช่ NaN และไม่ใช่ข้อความว่าง"""
  if series is None:
    return default
  for val in series:
    if pd.notna(val):
      text = str(val).strip()
      if text and text.lower() != "nan":
        return text
  return default


def _merge_authors_affiliations(series: pd.Series) -> str:
  """รวมรายชื่อผู้วิจัยและสังกัดทั้งหมดในผลงานเดียวกัน โดยไม่ให้ซ้ำกัน"""
  if series is None:
    return "N/A"
  seen = set()
  merged = []
  for val in series:
    if pd.notna(val):
      parts = [p.strip() for p in str(val).split(";")]
      for part in parts:
        if part and part.lower() != "nan" and part not in seen:
          seen.add(part)
          merged.append(part)
  return " ; ".join(merged) if merged else "N/A"


def search_papers(
    keyword: str,
    excel_path: str | Path | None = None,
    max_results: int = 50,
) -> str:
  """
    ค้นหาผลงานวิจัยจากไฟล์ Excel ที่ Split ผู้วิจัยแล้ว
    จัดกลุ่มตาม EID เพื่อไม่ให้แสดงผลงานซ้ำเมื่อมีผู้วิจัยหลายคน
    แล้วคืนค่าข้อความพร้อมแสดงผลบน Live Log Console
    """
  query = (keyword or "").strip()
  if not query:
    return (
        "[WARN] Please enter a search keyword (e.g., author, affiliation, EID,"
        " title, year, or quartile).\n"
    )

  try:
    target_file = resolve_excel_file(excel_path)
    df = pd.read_excel(target_file, dtype={COL_EID: str})
  except Exception as exc:
    return f"[ERROR] Failed to load Excel file: {exc}\n"

  if df.empty:
    return f"[INFO] File '{target_file.name}' contains no data.\n"

  searchable_candidates = [
      COL_TITLE,
      COL_AUTHORS_AFFIL,
      COL_SOURCE,
      COL_YEAR,
      COL_EID,
      COL_DOC_TYPE,
      COL_QUARTILE,
  ]
  searchable_cols = [c for c in searchable_candidates if c in df.columns]

  if not searchable_cols:
    return "[ERROR] No searchable columns found in the Excel file.\n"

  match_mask = pd.Series(False, index=df.index)
  for col in searchable_cols:
    match_mask = match_mask | df[col].astype(str).str.contains(
        query, case=False, na=False, regex=False
    )

  matched_rows = df[match_mask]
  if matched_rows.empty:
    return (
        f"[SEARCH] No matching papers found for keyword '{query}' in file"
        f" '{target_file.name}'.\n"
    )

  if COL_EID in df.columns:
    matched_eids = (
        matched_rows[COL_EID]
        .dropna()
        .astype(str)
        .map(str.strip)
        .loc[lambda s: s != ""]
        .unique()
        .tolist()
    )
    if matched_eids:
      grouped_source_df = df[
          df[COL_EID].astype(str).str.strip().isin(matched_eids)
      ].copy()
      grouped_source_df["_group_key"] = (
          grouped_source_df[COL_EID].astype(str).str.strip()
      )
    else:
      grouped_source_df = matched_rows.copy()
      grouped_source_df["_group_key"] = grouped_source_df.index.astype(str)
  else:
    grouped_source_df = matched_rows.copy()
    grouped_source_df["_group_key"] = grouped_source_df.index.astype(str)

  groups = list(grouped_source_df.groupby("_group_key", sort=False))
  total_papers = len(groups)
  display_groups = groups[:max_results]

  lines: list[str] = [
      "=" * 75,
      f'[SEARCH RESULT] Keyword: "{query}" | Found {total_papers} unique'
      f" paper(s) | File: {target_file.name}",
      "=" * 75,
  ]

  for idx, (group_key, group_df) in enumerate(display_groups, start=1):
    title_val = (
        _first_non_empty(group_df[COL_TITLE])
        if COL_TITLE in group_df.columns
        else "N/A"
    )
    authors_val = (
        _merge_authors_affiliations(group_df[COL_AUTHORS_AFFIL])
        if COL_AUTHORS_AFFIL in group_df.columns
        else "N/A"
    )
    source_val = (
        _first_non_empty(group_df[COL_SOURCE])
        if COL_SOURCE in group_df.columns
        else "N/A"
    )
    year_val = (
        _first_non_empty(group_df[COL_YEAR])
        if COL_YEAR in group_df.columns
        else "N/A"
    )
    doc_type_val = (
        _first_non_empty(group_df[COL_DOC_TYPE])
        if COL_DOC_TYPE in group_df.columns
        else "N/A"
    )
    eid_val = (
        _first_non_empty(group_df[COL_EID], default=str(group_key))
        if COL_EID in group_df.columns
        else str(group_key)
    )
    citescore_val = (
        _first_non_empty(group_df[COL_CITESCORE])
        if COL_CITESCORE in group_df.columns
        else "N/A"
    )
    percentile_val = (
        _first_non_empty(group_df[COL_PERCENTILE])
        if COL_PERCENTILE in group_df.columns
        else "N/A"
    )
    quartile_val = (
        _first_non_empty(group_df[COL_QUARTILE])
        if COL_QUARTILE in group_df.columns
        else "N/A"
    )

    lines.append(f"{idx}. Title: {title_val}")
    lines.append(f"   - Authors with affiliations: {authors_val}")
    lines.append(f"   - Source title: {source_val}")
    lines.append(f"   - Year: {year_val} | Document Type: {doc_type_val}")
    lines.append(f"   - EID: {eid_val}")
    lines.append(
        f"   - CiteScore: {citescore_val} | CiteScore Percentile:"
        f" {percentile_val} | Scopus Quartile: {quartile_val}"
    )
    lines.append("-" * 75)

  if total_papers > max_results:
    lines.append(
        f"[INFO] Showing first {max_results} of {total_papers} unique"
        " paper(s). Narrow down your keyword for more specific results.\n"
    )
  else:
    lines.append(f"[DONE] Displayed all {total_papers} unique paper(s).\n")

  return "\n".join(lines)


if __name__ == "__main__":
  test_kw = input("Enter search keyword: ").strip()
  print(search_papers(test_kw))