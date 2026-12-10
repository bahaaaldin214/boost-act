import os
import sys
import logging
import pandas as pd
import requests
from datetime import datetime, timedelta
from io import StringIO

logger = logging.getLogger(__name__)

# OBS project (BOOST_TOKEN): legacy 43327 kept; 41693 = Names & ID Numbers.
# Targeting / INT (TARGETING_TOKEN): 53846 = boost↔lab for 8xxx/9xxx.
# Later entries override earlier on the same boost_id when lab_id differs.
DEFAULT_REPORT_SOURCES = (
    ("obs", 43327),
    ("obs", 41693),
    ("int", 53846),
)


def _normalize_id_cell(value) -> str:
    """Normalize REDCap id cells to clean strings (avoid '8078.0' / 'nan')."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none"}:
        return ""
    # Combined dual-enrollment cells stay as-is (Save expands them later).
    if "," in text or ";" in text:
        return text
    try:
        return str(int(float(text)))
    except ValueError:
        return text


def _split_boost_cell(text: str) -> list[str]:
    """'7178, 8066' -> ['7178', '8066']; single ids pass through normalized.

    A combined cell means one person enrolled in both studies under one lab_id.
    Splitting it here lets a second report that lists the INT id on its own row
    (e.g. Targeting 53846) merge cleanly instead of leaving a non-numeric boost_id.
    """
    parts = [p.strip() for p in text.replace(";", ",").split(",")]
    return [_normalize_id_cell(p) for p in parts if _normalize_id_cell(p)]


class ID_COMPARISONS:

    def __init__(
        self,
        rdss_dir,
        token,
        daysago=None,
        targeting_token=None,
        report_sources=None,
    ) -> None:
        self.token = token
        self.targeting_token = (targeting_token or "").strip() or None
        self.rdss_dir = os.fspath(rdss_dir) if rdss_dir is not None else None
        if not self.rdss_dir:
            raise ValueError("RDSS directory is required to compare IDs.")
        self.daysago = daysago
        self.report_sources = tuple(report_sources or DEFAULT_REPORT_SOURCES)

    def compare_ids(self):
        """
        Pulls all files from RDSS
        Pulls the list from RedCap
        Compares IDs and returns a dictionary with two keys:
          - 'matches': normal matches mapping boost_id to a list of dicts (filename, labID, date)
          - 'duplicates': a list of dictionaries each with lab_id, boost_id, filenames (list), and dates (list)
        """
        # Retrieve the RedCap report and duplicates from report
        report, report_duplicates = self._return_report()
        # Retrieve the full RDSS file list and duplicate files merged with duplicates from report
        rdss, file_duplicates = self._rdss_file_list(report_duplicates, self.daysago)

        # Initialize the result dictionary for normal (non-duplicate) matches
        result = {}

        # Iterate over the rows in the cleaned RedCap report
        seen_pairs = set()
        for _, row in report.iterrows():
            boost_id = str(row["boost_id"])
            lab_id = str(row["lab_id"])

            # Several report rows for one (boost_id, lab_id) must not append the
            # lab's files once per row.
            if (boost_id, lab_id) in seen_pairs:
                continue
            seen_pairs.add((boost_id, lab_id))

            # Find matching files in the RDSS list
            rdss_matches = rdss[rdss["ID"] == lab_id]
            if not rdss_matches.empty:
                if boost_id not in result:
                    result[boost_id] = []
                for _, match_row in rdss_matches.iterrows():
                    result[boost_id].append(
                        {
                            "filename": match_row["filename"],
                            "labID": lab_id,
                            "date": match_row["Date"],
                        }
                    )

        # Process duplicates into the desired structure.
        duplicates_dict = []
        if not file_duplicates.empty:
            # Group by lab_id and boost_id; each group represents one duplicate combination.
            grouped = file_duplicates.groupby(["lab_id", "boost_id"])
            for (lab_id, boost_id), group in grouped:
                duplicates_dict.append(
                    {
                        "lab_id": lab_id,
                        "boost_id": boost_id,
                        "filenames": group["filename"].tolist(),
                        "dates": group["Date"].tolist(),
                    }
                )
        else:
            logger.info("Found no duplicates.")

        return {"matches": result, "duplicates": duplicates_dict}

    def _token_for(self, project: str) -> str | None:
        if project == "obs":
            tok = (self.token or "").strip()
            return tok or None
        if project == "int":
            return self.targeting_token
        raise ValueError(f"Unknown report project key: {project}")

    def _fetch_report_csv(self, project: str, report_id: int) -> pd.DataFrame | None:
        """Fetch one REDCap report. Soft-fail (None) on missing token / API error."""
        token = self._token_for(project)
        label = f"{project}:{report_id}"
        if not token:
            logger.warning(
                "Skipping REDCap report %s — no token configured for project=%s",
                label,
                project,
            )
            return None

        url = "https://redcap.icts.uiowa.edu/redcap/api/"
        data = {
            "token": token,
            "content": "report",
            "report_id": report_id,
            "format": "csv",
        }
        try:
            r = requests.post(url, data=data, timeout=180)
        except requests.RequestException as exc:
            logger.error("REDCap request failed for %s: %s", label, exc)
            return None

        body = (r.text or "").strip()
        if r.status_code != 200 or body.startswith("ERROR"):
            logger.warning(
                "REDCap report %s unavailable (status=%s): %s",
                label,
                r.status_code,
                body[:200].replace("\n", " "),
            )
            return None

        df = pd.read_csv(StringIO(r.text))
        if "boost_id" not in df.columns or "lab_id" not in df.columns:
            logger.warning(
                "REDCap report %s missing boost_id/lab_id columns: %s",
                label,
                list(df.columns),
            )
            return None

        slim = df[["boost_id", "lab_id"]].copy()
        slim["boost_id"] = slim["boost_id"].map(_normalize_id_cell)
        slim["lab_id"] = slim["lab_id"].map(_normalize_id_cell)
        slim = slim[(slim["boost_id"] != "") & (slim["lab_id"] != "")]
        slim["_source"] = label
        logger.info(
            "REDCap report %s loaded: %s rows with boost_id+lab_id",
            label,
            len(slim),
        )
        return slim.reset_index(drop=True)

    @staticmethod
    def _merge_report_frames(frames: list[pd.DataFrame]) -> pd.DataFrame:
        """Concatenate reports; later sources win on boost_id lab conflicts."""
        if not frames:
            return pd.DataFrame(columns=["boost_id", "lab_id", "_source"])

        merged: dict[str, tuple[str, str]] = {}
        for frame in frames:
            for _, row in frame.iterrows():
                lab = _normalize_id_cell(row["lab_id"])
                src = str(row.get("_source", ""))
                for boost in _split_boost_cell(_normalize_id_cell(row["boost_id"])):
                    if not lab:
                        continue
                    if boost in merged and merged[boost][0] != lab:
                        logger.warning(
                            "boost_id %s lab conflict: %s (%s) overridden by %s (%s)",
                            boost,
                            merged[boost][0],
                            merged[boost][1],
                            lab,
                            src,
                        )
                    merged[boost] = (lab, src)

        rows = [
            {"boost_id": boost, "lab_id": lab, "_source": src}
            for boost, (lab, src) in merged.items()
        ]
        return pd.DataFrame(rows)

    def _return_report(self):
        """
        Pull boost_id↔lab_id maps from configured REDCap reports (OBS + Targeting),
        merge them, then apply the existing duplicate / dual-enrollment filters.

        returns:
            df_cleaned: dataframe with duplicates removed and problematic boost_ids excluded
            duplicate_rows: dataframe of duplicate rows
        """
        frames: list[pd.DataFrame] = []
        for project, report_id in self.report_sources:
            frame = self._fetch_report_csv(project, int(report_id))
            if frame is not None and not frame.empty:
                frames.append(frame)

        df = self._merge_report_frames(frames)
        if df.empty:
            print(
                "error! no usable REDCap boost_id/lab_id rows from any configured report "
                f"({', '.join(f'{p}:{r}' for p, r in self.report_sources)})"
            )
            sys.exit(1)

        # Drop helper column before downstream logic that expects lab_id/boost_id only.
        if "_source" in df.columns:
            df = df.drop(columns=["_source"])

        # identify boost_ids associated with multiple lab_ids.
        boost_id_counts = df.groupby("boost_id")["lab_id"].nunique()
        problematic_boost_ids = boost_id_counts[boost_id_counts > 1].index.tolist()

        if problematic_boost_ids:
            logger.critical(
                "found boost_id(s) with multiple lab_ids: %s. these entries will be removed from processing.",
                ", ".join(map(str, problematic_boost_ids)),
            )
            df = df[~df["boost_id"].isin(problematic_boost_ids)]
            print(df)

        # identify and separate duplicate rows based on any column.
        duplicate_rows = df[df.duplicated(keep=False)]
        df_cleaned = df.drop_duplicates(keep=False)

        # Dual enrollment: same lab_id mapped to OBS (<8000) + INT (>=8000) boost IDs.
        # Route those rows through the duplicates path so Save can split OBS vs INT sessions.
        if not df_cleaned.empty and {"lab_id", "boost_id"}.issubset(df_cleaned.columns):
            lab_boost_n = df_cleaned.groupby("lab_id")["boost_id"].nunique()
            multi_lab_ids = lab_boost_n[lab_boost_n > 1].index.tolist()
            # Save can only split exactly one OBS (<8000) + one INT (>=8000) id per
            # lab; anything else would abort the whole run, so drop it with a warning.
            bad_lab_ids = []
            for lab_id in multi_lab_ids:
                cells = list(df_cleaned.loc[df_cleaned["lab_id"] == lab_id, "boost_id"])
                ids = [int(b) for b in cells if str(b).isdigit()]
                if (
                    len(ids) != len(cells)
                    or sum(b < 8000 for b in ids) != 1
                    or sum(b >= 8000 for b in ids) != 1
                ):
                    bad_lab_ids.append(lab_id)
            if bad_lab_ids:
                logger.warning(
                    "lab_id(s) shared by boost_ids that are not one OBS + one INT id; "
                    "skipped: %s",
                    "; ".join(
                        f"{lab}={','.join(df_cleaned.loc[df_cleaned['lab_id'] == lab, 'boost_id'])}"
                        for lab in bad_lab_ids
                    ),
                )
                df_cleaned = df_cleaned[~df_cleaned["lab_id"].isin(bad_lab_ids)]
                multi_lab_ids = [lab for lab in multi_lab_ids if lab not in bad_lab_ids]
            if multi_lab_ids:
                logger.info(
                    "lab_id(s) with multiple boost_ids (dual enrollment): %s",
                    ", ".join(map(str, multi_lab_ids)),
                )
                multi_rows = df_cleaned[df_cleaned["lab_id"].isin(multi_lab_ids)]
                df_cleaned = df_cleaned[~df_cleaned["lab_id"].isin(multi_lab_ids)]
                duplicate_rows = (
                    pd.concat([duplicate_rows, multi_rows], ignore_index=True)
                    if not duplicate_rows.empty
                    else multi_rows.copy()
                )

        if not duplicate_rows.empty:
            logger.info("duplicate rows found:\n%s", duplicate_rows)
        if df_cleaned.empty:
            logger.warning("no unique rows remain after removing duplicates.")
        else:
            print(df_cleaned.head(), len(df_cleaned))

        return df_cleaned, duplicate_rows

    def _rdss_file_list(self, duplicates, daysago=None):
        """
        extracts the first string before the space and the date from filenames ending with .csv
        in the specified folder and stores them in a dataframe.

        Also, merges the file list with duplicate report entries based on lab_id.

        Returns:
            df: DataFrame of all file entries
            merged_df: DataFrame of file entries that match duplicate lab_ids from the report
        """
        extracted_data = []

        # Loop through all files in the rdss_dir folder.
        rdss_dir = self.rdss_dir
        if not os.path.isdir(rdss_dir):
            raise FileNotFoundError(f"RDSS directory not found: {rdss_dir}")
        for filename in os.listdir(rdss_dir):
            if filename.endswith(".csv"):
                try:
                    base_name = filename.split(" ")[0]  # Extract lab_id
                    date_part = filename.split("(")[1].split(")")[0]  # Extract date
                    extracted_data.append(
                        {"ID": base_name, "Date": date_part, "filename": filename}
                    )
                except IndexError:
                    logger.warning(
                        "Skipping RDSS file with unexpected format: %s",
                        filename,
                    )

        df = pd.DataFrame(extracted_data)
        logger.info("RDSS csv candidates found: %s", len(df))

        if not df.empty:
            df["Date"] = pd.to_datetime(df["Date"], errors="coerce")

            # Nothing before the study start is ever processed.
            df = df[df["Date"] >= "2024-08-05"]
            if daysago:
                cutoff_date = datetime.today() - timedelta(days=daysago)
                # A participant with any new file brings all their files, so a newly
                # landed visit (e.g. ses-4) also backfills earlier visits that were
                # never staged. Already-staged files are skipped by Save.
                recent_ids = set(df.loc[df["Date"] >= cutoff_date, "ID"])
                backfill = df[df["ID"].isin(recent_ids) & (df["Date"] < cutoff_date)]
                logger.info(
                    "Applying RDSS recency filter: last %s days (cutoff=%s); "
                    "%s participants with new files, %s older files of theirs kept",
                    daysago,
                    cutoff_date.date(),
                    len(recent_ids),
                    len(backfill),
                )
                df = df[df["ID"].isin(recent_ids)]
            else:
                logger.info(
                    "Applying default RDSS date threshold filter: %s",
                    "2024-08-05",
                )

            logger.info("RDSS files remaining after date filter: %s", len(df))

        # Filter the file list to only include rows where ID is in the duplicate report (if any)
        if not duplicates.empty:
            matched_df = df[df["ID"].isin(duplicates["lab_id"])]
            # Merge with the duplicates to bring in boost_id information from the report
            merged_df = matched_df.merge(duplicates, left_on="ID", right_on="lab_id")
        else:
            merged_df = pd.DataFrame()
            if df.empty:
                logger.info("No RDSS files found after filtering.")
        logger.info("RDSS duplicate-overlap rows: %s", len(merged_df))

        return df, merged_df


# REPORT EXAMPLE
"""  lab_id  boost_id
0     1023      8022
1     1043      7062
2     1093      6011
3     1097      6012
4     1098      6013
..     ...       ...
90    1192      7058
91    1193      7059
"""


# RDSS EXAMPLE
"""        ID        Date                  filename
0     1005  2022-05-10  1005 (2022-05-10)RAW.csv
1     1023  2022-04-30  1023 (2022-04-30)RAW.csv
2     1027  2022-04-26  1027 (2022-04-26)RAW.csv
3     1016  2022-03-23  1016 (2022-03-23)RAW.csv
4      994  2022-05-13   994 (2022-05-13)RAW.csv
...    ...         ...                       ...
1152   584  2018-09-15   584 (2018-09-15)RAW.csv
1153   584  2018-10-16   584 (2018-10-16)RAW.csv"""

# TOKEN FOR REFERENCE
