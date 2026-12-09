import csv
import html
import os
import random
import re
import smtplib
import tempfile
import sys
import time
import webbrowser
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Dict, List, Optional, Tuple


# ----------------------------- Configuration ----------------------------- #
# Repo root (intern-outreach/). All relative paths in .env resolve from here, whatever the cwd.
ROOT = Path(__file__).resolve().parent.parent
STARTUP_SHEET = "sheets/Startup_Contacts.csv"


def load_env_file(env_path: str = ".env") -> None:
    path = Path(env_path)
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
            value = value[1:-1]

        # Keep explicitly exported environment values as higher priority.
        os.environ.setdefault(key, value)


load_env_file(str(ROOT / ".env"))


def _pop_cli_sheet() -> Optional[str]:
    """Accept `--csv PATH` or `--startups` anywhere on the command line, then strip them from argv."""
    args = sys.argv[1:]
    chosen: Optional[str] = None
    if "--startups" in args:
        args.remove("--startups")
        chosen = STARTUP_SHEET
    if "--csv" in args:
        i = args.index("--csv")
        if i + 1 >= len(args):
            sys.exit("--csv needs a path")
        chosen = args[i + 1]
        del args[i : i + 2]
    sys.argv = [sys.argv[0]] + args
    return chosen


def resolve(path: str) -> str:
    p = Path(path)
    return str(p if p.is_absolute() else ROOT / p)


_CLI_SHEET = _pop_cli_sheet()


def env_str(key: str, default: str = "") -> str:
    return os.getenv(key, default).strip()


def env_bool(key: str, default: bool = False) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.strip().upper() in {"TRUE", "1", "YES", "Y"}


def env_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, str(default)))
    except ValueError:
        return default


def env_float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except ValueError:
        return default


CSV_PATH = resolve(_CLI_SHEET or env_str("CSV_PATH", "sheets/Company_DB.csv"))
_resume = env_str("RESUME_ATTACHMENT_PATH", "resume.pdf")
RESUME_ATTACHMENT_PATH: Optional[str] = resolve(_resume) if _resume else None
RESUME_LINK = env_str("RESUME_LINK")
MAIN_TEMPLATE_PATH = resolve(env_str("MAIN_TEMPLATE_PATH", "emailer/templates/main_email.md"))
FOLLOWUP_TEMPLATE_PATH = resolve(env_str("FOLLOWUP_TEMPLATE_PATH", "emailer/templates/followup_email.md"))

GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 587
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")

TEST_MODE = env_bool("TEST_MODE", False)
TEST_EMAIL = env_str("TEST_EMAIL")
DRY_RUN = env_bool("DRY_RUN", False)

DEFAULT_SUBJECT = env_str("DEFAULT_SUBJECT", "Summer In-Office Internship Interest")
FOLLOWUP_SUBJECT = env_str("FOLLOWUP_SUBJECT", "Following Up: Internship Interest")

BATCH_SIZE = env_int("BATCH_SIZE", 15)
BATCH_COOLDOWN_SECONDS = env_float("BATCH_COOLDOWN_SECONDS", 10)
MIN_DELAY_SECONDS = env_float("MIN_DELAY_SECONDS", 1)
MAX_DELAY_SECONDS = env_float("MAX_DELAY_SECONDS", 2)

CSV_READ_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")


def load_template(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


# Templates live in separate files: edit templates/*.md directly.
MAIN_EMAIL_TEMPLATE = load_template(MAIN_TEMPLATE_PATH)
FOLLOWUP_EMAIL_TEMPLATE = load_template(FOLLOWUP_TEMPLATE_PATH)

# ----------------------------- Utilities ----------------------------- #
def log(level: str, message: str) -> None:
    print(f"[{level}] {message}")


def normalize_bool(value: str) -> bool:
    return str(value).strip().upper() in {"TRUE", "1", "YES", "Y"}


def bool_to_csv(value: bool) -> str:
    return "TRUE" if value else "FALSE"


# Every status the tracker UI (python -m tracker) can write. Only "null" rows get the first email and
# only "email_sent" rows get the follow-up, so replied / dead_end / bounced rows are never emailed again.
KNOWN_STATUSES = (
    "null", "email_sent", "followup_sent", "replied", "interested", "interviewing", "offer", "dead_end", "bounced",
)


def normalize_status(value: str) -> str:
    raw = (value or "").strip().lower()
    if raw in {"", "none", "null"}:
        return "null"
    if raw in {"followup_sent", "follow_up_sent"}:
        return "followup_sent"
    if raw in {"dead", "dead end", "dead-end"}:
        return "dead_end"
    # Unknown text (something typed by hand) is kept as-is: it is not "null", so the row is never emailed.
    return raw


def parse_first_email(raw_email: str) -> str:
    if not raw_email:
        return ""
    parts = [part.strip() for part in raw_email.split(",")]
    for candidate in parts:
        if "@" in candidate and "." in candidate:
            return candidate
    return parts[0] if parts else ""


def format_name(raw_name: str) -> str:
    if not raw_name:
        return "There"
    first = raw_name.strip().split()[0]
    return first.capitalize()


def format_company(raw_company: str) -> str:
    if not raw_company:
        return "Your Company"
    return raw_company.strip().title()


def find_column(columns: List[str], target: str) -> Optional[str]:
    target_key = target.strip().lower()
    for column in columns:
        if (column or "").strip().lower() == target_key:
            return column
    return None


def read_csv_with_fallback(path: Path) -> Tuple[List[Dict[str, str]], List[str], str]:
    last_error: Optional[UnicodeDecodeError] = None
    for encoding in CSV_READ_ENCODINGS:
        try:
            with path.open("r", newline="", encoding=encoding) as handle:
                reader = csv.DictReader(handle)
                source_columns = reader.fieldnames or []
                rows = list(reader)
            return rows, source_columns, encoding
        except UnicodeDecodeError as exc:
            last_error = exc
            continue

    if last_error is not None:
        raise last_error
    raise ValueError("Unable to read CSV file with configured encodings.")


def load_csv(path: str) -> Tuple[List[Dict[str, str]], List[str], bool, str]:
    csv_path = Path(path)
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {path}")

    rows, source_columns, source_encoding = read_csv_with_fallback(csv_path)

    company_col = find_column(source_columns, "Company")
    name_col = find_column(source_columns, "Name")
    email_col = find_column(source_columns, "Email")
    status_col = find_column(source_columns, "Status")
    replied_col = find_column(source_columns, "Replied")
    followup_col = find_column(source_columns, "FollowUpSent")

    required_missing = []
    if not company_col:
        required_missing.append("Company")
    if not name_col:
        required_missing.append("Name")
    if not email_col:
        required_missing.append("Email")
    if required_missing:
        raise ValueError(f"CSV missing required columns: {', '.join(required_missing)}")

    normalized_rows: List[Dict[str, str]] = []
    for row in rows:
        if status_col:
            status_value = normalize_status(row.get(status_col, "null"))
        else:
            replied = normalize_bool(row.get(replied_col, "FALSE") if replied_col else "FALSE")
            followup_sent = normalize_bool(row.get(followup_col, "FALSE") if followup_col else "FALSE")
            if replied:
                status_value = "replied"
            elif followup_sent:
                status_value = "followup_sent"
            else:
                status_value = "null"

        normalized_rows.append(
            {
                "Name": (row.get(name_col, "") or "").strip(),
                "Company": (row.get(company_col, "") or "").strip(),
                "Email": parse_first_email((row.get(email_col, "") or "").strip()),
                "Status": status_value,
            }
        )

    output_fieldnames = ["Name", "Company", "Email", "Status"]
    needs_rewrite = (
        source_columns != output_fieldnames
        or not status_col
        or any("," in (row.get(email_col, "") or "") for row in rows)
    )
    return normalized_rows, output_fieldnames, needs_rewrite, source_encoding


def save_csv(path: str, rows: List[Dict[str, str]], fieldnames: List[str], encoding: str = "utf-8-sig") -> None:
    csv_path = Path(path)
    temp_fd, temp_path = tempfile.mkstemp(prefix="contacts_", suffix=".csv", dir=str(csv_path.parent))
    os.close(temp_fd)

    try:
        with open(temp_path, "w", newline="", encoding=encoding) as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temp_path, csv_path)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def template_to_html(template_text: str) -> str:
    lines = template_text.splitlines()
    html_parts: List[str] = []
    in_list = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            if in_list:
                html_parts.append("</ul>")
                in_list = False
            html_parts.append("<br>")
            continue

        escaped = html.escape(stripped)
        escaped = re.sub(
            r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
            r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>',
            escaped,
        )
        escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
        escaped = re.sub(r"\*(.+?)\*", r"<em>\1</em>", escaped)

        if stripped.startswith("* "):
            if not in_list:
                html_parts.append('<ul class="mail-list">')
                in_list = True
            item = stripped[2:].strip()
            item_escaped = html.escape(item)
            item_escaped = re.sub(
                r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
                r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>',
                item_escaped,
            )
            item_escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", item_escaped)
            item_escaped = re.sub(r"\*(.+?)\*", r"<em>\1</em>", item_escaped)
            html_parts.append(f"<li>{item_escaped}</li>")
        else:
            if in_list:
                html_parts.append("</ul>")
                in_list = False
            html_parts.append(f'<p class="mail-paragraph">{escaped}</p>')

    if in_list:
        html_parts.append("</ul>")

    return "\n".join(html_parts)


def render_email_html(template: str, name: str, company: str) -> str:
    body = template.format(
        name=name,
        company=company,
        resume_link=RESUME_LINK,
    )
    content = template_to_html(body)
    return f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Email</title>
    <style>
      body {{
        margin: 0;
        padding: 0;
        background: #f5f7fb;
        color: #1f2937;
        font-family: "Segoe UI", Arial, Helvetica, sans-serif;
        line-height: 1.65;
      }}
      .mail-wrapper {{
        padding: 24px 12px;
      }}
      .mail-card {{
        max-width: 700px;
        margin: 0 auto;
        background: #ffffff;
        border: 1px solid #e5e7eb;
        border-radius: 14px;
        padding: 28px 30px;
        box-shadow: 0 8px 24px rgba(15, 23, 42, 0.08);
      }}
      .mail-title {{
        margin: 0 0 16px 0;
        font-size: 18px;
        font-weight: 700;
        color: #111827;
      }}
      .mail-divider {{
        border: 0;
        border-top: 1px solid #e5e7eb;
        margin: 0 0 22px 0;
      }}
      .mail-content {{
        font-size: 15px;
      }}
      .mail-paragraph {{
        margin: 0 0 14px 0;
      }}
      .mail-list {{
        margin: 0 0 16px 0;
        padding-left: 20px;
      }}
      .mail-list li {{
        margin: 0 0 10px 0;
      }}
      .mail-footer {{
        margin-top: 24px;
        padding-top: 14px;
        border-top: 1px solid #eef2f7;
        font-size: 12px;
        color: #6b7280;
      }}
      strong {{
        color: #111827;
      }}
      @media only screen and (max-width: 640px) {{
        .mail-card {{
          padding: 20px 18px;
          border-radius: 10px;
        }}
      }}
    </style>
  </head>
  <body>
    <div class="mail-wrapper">
      <div class="mail-card">
        <h2 class="mail-title">Internship Interest</h2>
        <hr class="mail-divider">
        <div class="mail-content">
          {content}
        </div>
        <div class="mail-footer">
          Sent via direct outreach from Sarthak Niranjan
        </div>
      </div>
    </div>
  </body>
</html>"""


def create_message(
    sender: str,
    recipient: str,
    subject: str,
    html_body: str,
    attachment_path: Optional[str] = None,
) -> MIMEMultipart:
    message = MIMEMultipart()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.attach(MIMEText(html_body, "html", "utf-8"))

    if attachment_path:
        attachment_file = Path(resolve(attachment_path))
        if attachment_file.exists() and attachment_file.is_file():
            with attachment_file.open("rb") as handle:
                part = MIMEApplication(handle.read(), Name=attachment_file.name)
            part["Content-Disposition"] = f'attachment; filename="{attachment_file.name}"'
            message.attach(part)
        else:
            log("WARN", f"Attachment not found, skipped: {attachment_path}")

    return message


def send_email(
    smtp: smtplib.SMTP,
    row: Dict[str, str],
    subject: str,
    template: str,
    attachment_path: Optional[str] = None,
) -> bool:
    name = format_name(row.get("Name", ""))
    company = format_company(row.get("Company", ""))
    actual_email = (row.get("Email") or "").strip()

    if not actual_email:
        log("ERROR", f"Missing email for {name} ({company}); skipping row.")
        return False

    to_email = TEST_EMAIL if TEST_MODE else actual_email
    html_body = render_email_html(template, name=name, company=company)
    message = create_message(
        sender=GMAIL_ADDRESS,
        recipient=to_email,
        subject=subject,
        html_body=html_body,
        attachment_path=attachment_path,
    )

    log("INFO", f"Sending email to {name} ({company})")
    if TEST_MODE and to_email != actual_email:
        log("TEST MODE", f"Redirected email from {actual_email} -> {to_email}")

    if DRY_RUN:
        log("DRY RUN", f"Would send subject '{subject}' to {to_email}")
        return True

    try:
        smtp.sendmail(GMAIL_ADDRESS, to_email, message.as_string())
        log("SUCCESS", "Email sent")
        return True
    except Exception as exc:  # noqa: BLE001
        log("ERROR", f"SMTP failure for {to_email}: {exc}")
        return False


def send_followup(smtp: smtplib.SMTP, row: Dict[str, str]) -> bool:
    return send_email(
        smtp=smtp,
        row=row,
        subject=FOLLOWUP_SUBJECT,
        template=FOLLOWUP_EMAIL_TEMPLATE,
        attachment_path=None,
    )


def get_index_range(total: int) -> Tuple[int, int]:
    while True:
        try:
            start = int(input(f"Start index (0 to {max(total - 1, 0)}): ").strip())
            end = int(input(f"End index inclusive (0 to {max(total - 1, 0)}): ").strip())
            if start < 0 or end < 0 or start >= total or end >= total or start > end:
                log("WARN", "Invalid range. Please try again.")
                continue
            return start, end
        except ValueError:
            log("WARN", "Please enter valid integer indices.")


def get_mode() -> str:
    while True:
        mode = input("Mode ('send', 'followup' or 'preview'): ").strip().lower()
        if mode in {"send", "followup", "preview"}:
            return mode
        log("WARN", "Invalid mode. Type 'send', 'followup' or 'preview'.")


def preview_emails(rows: List[Dict[str, str]], index: int = 0) -> None:
    """Render both emails for one CSV row to previews/*.html and open them in the browser."""
    row = rows[index] if rows else {"Name": "", "Company": ""}
    name = format_name(row.get("Name", ""))
    company = format_company(row.get("Company", ""))
    out_dir = ROOT / "emailer" / "previews"
    out_dir.mkdir(exist_ok=True)
    for label, subject, template in (
        ("main", DEFAULT_SUBJECT, MAIN_EMAIL_TEMPLATE),
        ("followup", FOLLOWUP_SUBJECT, FOLLOWUP_EMAIL_TEMPLATE),
    ):
        html_body = render_email_html(template, name=name, company=company)
        banner = (
            f'<div style="font-family:monospace;background:#fff3cd;padding:10px 16px;border-bottom:1px solid #e0c97f">'
            f"PREVIEW &middot; Subject: <b>{html.escape(subject)}</b> &middot; To: {html.escape(row.get('Email', ''))}"
            f"</div>"
        )
        html_body = html_body.replace("<body>", "<body>" + banner, 1)
        out_path = out_dir / f"{label}_email.html"
        out_path.write_text(html_body, encoding="utf-8")
        log("PREVIEW", f"Wrote {out_path.resolve()}")
        webbrowser.open(out_path.resolve().as_uri())


def main() -> None:
    log("INFO", f"Loading contacts from {CSV_PATH}")
    try:
        rows, fieldnames, needs_rewrite, source_encoding = load_csv(CSV_PATH)
    except Exception as exc:  # noqa: BLE001
        log("ERROR", str(exc))
        return

    if not rows:
        log("WARN", "CSV is empty. Nothing to process.")
        return

    if len(sys.argv) > 1 and sys.argv[1].lower() == "preview":
        index = int(sys.argv[2]) if len(sys.argv) > 2 else 0
        index = max(0, min(index, len(rows) - 1))
        preview_emails(rows, index)
        return

    if needs_rewrite:
        save_csv(CSV_PATH, rows, fieldnames, encoding=source_encoding)
        log("INFO", "CSV normalized to expected schema: Name,Company,Email,Status")

    log("INFO", f"TEST_MODE={TEST_MODE} DRY_RUN={DRY_RUN}")

    start, end = get_index_range(len(rows))
    mode = get_mode()
    if mode == "preview":
        preview_emails(rows, start)
        return
    selected_rows = rows[start : end + 1]
    selected_status = [row["Status"] for row in selected_rows]

    if GMAIL_ADDRESS == "your_email@gmail.com" or GMAIL_APP_PASSWORD == "your_app_password":
        log("WARN", "Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD before sending real emails.")
        if not DRY_RUN:
            log("WARN", "Continuing only because TEST_MODE may be enabled.")

    smtp: Optional[smtplib.SMTP] = None
    if not DRY_RUN:
        try:
            smtp = smtplib.SMTP(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT)
            smtp.starttls()
            smtp.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
        except Exception as exc:  # noqa: BLE001
            log("ERROR", f"SMTP setup failed: {exc}")
            return

    total = len(selected_rows)
    processed = 0
    sent_count = 0
    attempted_for_batch = 0
    csv_updated = False

    try:
        for offset, row in enumerate(selected_rows):
            processed += 1
            absolute_index = start + offset
            log("INFO", f"Progress {processed}/{total} (CSV row index: {absolute_index})")

            try:
                if mode == "send":
                    status = normalize_status(row.get("Status", "null"))
                    if status != "null":
                        log("SKIP", f"Status is '{status}', skipping initial send.")
                        continue

                    success = send_email(
                        smtp=smtp,  # type: ignore[arg-type]
                        row=row,
                        subject=DEFAULT_SUBJECT,
                        template=MAIN_EMAIL_TEMPLATE,
                        attachment_path=RESUME_ATTACHMENT_PATH,
                    )
                    if success and not DRY_RUN:
                        rows[absolute_index]["Status"] = "email_sent"
                        csv_updated = True
                else:
                    status = normalize_status(row.get("Status", "null"))
                    if status != "email_sent":
                        log("SKIP", f"Follow-up requires status 'email_sent' (found '{status}').")
                        continue

                    success = send_followup(smtp=smtp, row=row)  # type: ignore[arg-type]
                    if success and not DRY_RUN:
                        rows[absolute_index]["Status"] = "followup_sent"
                        csv_updated = True

                attempted_for_batch += 1
                if success:
                    sent_count += 1
            except Exception as exc:  # noqa: BLE001
                log("ERROR", f"Unexpected row failure: {exc}")
                continue

            if processed < total:
                delay = random.uniform(MIN_DELAY_SECONDS, MAX_DELAY_SECONDS)
                log("WAIT", f"Sleeping {delay:.1f} seconds...")
                time.sleep(delay)

            if attempted_for_batch >= BATCH_SIZE and processed < total:
                log("COOLDOWN", f"Batch complete. Sleeping {BATCH_COOLDOWN_SECONDS} seconds...")
                time.sleep(BATCH_COOLDOWN_SECONDS)
                attempted_for_batch = 0

        if csv_updated:
            # Re-read the sheet and change only the rows sent in this run, so statuses set meanwhile
            # (in the tracker UI or by hand) are kept.
            changed = {i: rows[i]["Status"] for i in range(start, end + 1) if rows[i]["Status"] != selected_status[i - start]}
            fresh, _, _, fresh_encoding = load_csv(CSV_PATH)
            if len(fresh) == len(rows):
                for i, status in changed.items():
                    fresh[i]["Status"] = status
                rows, source_encoding = fresh, fresh_encoding
            save_csv(CSV_PATH, rows, fieldnames, encoding=source_encoding)
            log("SUCCESS", "CSV updated with latest Status for processed rows in selected range.")

    finally:
        if smtp is not None:
            smtp.quit()

    log("INFO", f"Completed. Successful sends: {sent_count}/{total}")


if __name__ == "__main__":
    main()
