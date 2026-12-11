import pytest

from enricher.extract.emails import extract_emails, is_free_mail, is_generic
from enricher.extract.names import ParsedName, bucket_for_title, candidates, infer_pattern, parse_name, shape_pattern

INDIAN_NAMES = [
    ("Priya Sharma", "priya", "sharma"),
    ("Dr. Priya S. Sharma", "priya", "sharma"),
    ("R. Karthik", "karthik", ""),
    ("A. R. Rahman", "rahman", ""),
    ("CA Rohit Kumar Gupta", "rohit", "gupta"),
    ("Shri Ramesh Babu", "ramesh", "babu"),
    ("Smt. Sunita Devi", "sunita", "devi"),
    ("Er. Vikram Singh Rathore", "vikram", "rathore"),
    ("Adv. Meera Nair", "meera", "nair"),
    ("Prof. Anand Kumar", "anand", "kumar"),
    ("Nikhil (Nik) Kamath", "nikhil", "kamath"),
    ("Sundar Pichai, PhD", "sundar", "pichai"),
    ("Mary-Jane D'Souza", "maryjane", "dsouza"),
    ("José García Jr.", "jose", "garcia"),
    ("Aarav", "aarav", ""),
    ("RK Sharma", "sharma", ""),
    ("Venkatesh Iyer", "venkatesh", "iyer"),
    ("Mohammed Ali Khan", "mohammed", "khan"),
    ("S. Lakshmi Narayanan", "lakshmi", "narayanan"),
    ("Deepinder Goyal", "deepinder", "goyal"),
    ("Li Wei", "li", "wei"),
    ("Mr Ajay Pal Singh", "ajay", "singh"),
]


@pytest.mark.parametrize("raw,first,last", INDIAN_NAMES)
def test_parse_indian_names(raw, first, last):
    p = parse_name(raw)
    assert (p.first, p.last) == (first, last)


def test_infer_pattern_multiple_templates():
    ex = [("priya.sharma@acme.in", "Priya Sharma"), ("rohit.gupta@acme.in", "Rohit Kumar Gupta"), ("careers@acme.in", "")]
    assert infer_pattern(ex) == ("{first}.{last}", 1.0, 2)
    ex2 = [("psharma@acme.in", "Priya Sharma"), ("rgupta@acme.in", "Rohit Gupta"), ("anand@acme.in", "Anand Kumar")]
    tpl, conf, n = infer_pattern(ex2)
    assert tpl == "{f}{last}" and conf == pytest.approx(2 / 3, abs=1e-3) and n == 2


def test_infer_pattern_conflicting_evidence_prefers_specific_on_tie():
    ex = [("priya@acme.in", "Priya Sharma"), ("rohit.gupta@acme.in", "Rohit Gupta")]
    tpl, conf, n = infer_pattern(ex)
    assert tpl == "{first}.{last}" and conf == 0.5


def test_infer_pattern_nothing_usable():
    assert infer_pattern([("hello@acme.in", ""), ("x@acme.in", None)]) == (None, 0.0, 0)


def test_shape_pattern_fallback():
    assert shape_pattern(["p.sharma", "r.gupta", "info"]) == "{f}.{last}"
    assert shape_pattern(["priya.sharma", "rohit.gupta"]) == "{first}.{last}"
    assert shape_pattern([]) is None


def test_candidates_known_pattern_and_companion():
    n = parse_name("Priya Sharma")
    assert candidates(n, "acme.in", pattern="{first}.{last}", pattern_confidence=0.9, company_type="startup") == [("priya.sharma@acme.in", "{first}.{last}", 0.9)]
    weak = candidates(n, "acme.in", pattern="{first}.{last}", pattern_confidence=0.5, company_type="startup")
    assert [e for e, _, _ in weak] == ["priya.sharma@acme.in", "psharma@acme.in"]


def test_candidates_priors_by_company_type_and_single_token():
    n = parse_name("Priya Sharma")
    assert [e for e, _, _ in candidates(n, "acme.in", pattern=None, pattern_confidence=0, company_type="startup")] == ["priya@acme.in", "priya.sharma@acme.in", "psharma@acme.in"]
    assert [e for e, _, _ in candidates(n, "acme.in", pattern=None, pattern_confidence=0, company_type="established")] == ["priya.sharma@acme.in", "psharma@acme.in", "priya@acme.in"]
    assert candidates(parse_name("Aarav"), "acme.in", pattern=None, pattern_confidence=0, company_type="startup") == [("aarav@acme.in", "{first}", 0.4)]
    assert candidates(ParsedName("", "", ()), "acme.in", pattern=None, pattern_confidence=0, company_type=None) == []


@pytest.mark.parametrize("title,bucket", [
    ("Co-Founder & CTO", "cto"), ("Chief Executive Officer", "founder"), ("Founder", "founder"), ("Head of Engineering", "eng_head"),
    ("VP Engineering", "eng_head"), ("Director of Engineering", "eng_head"), ("Engineering Manager", "eng_manager"), ("Tech Lead", "tech_lead"),
    ("Staff Engineer", "tech_lead"), ("Talent Acquisition Lead", "recruiter"), ("HR Manager", "recruiter"), ("Senior Software Engineer", "other"),
    ("Marketing Head", "other"), (None, "other"),
])
def test_bucket_for_title(title, bucket):
    assert bucket_for_title(title) == bucket


def test_extract_emails_mailto_text_obfuscated_and_filters():
    html = '''<a href="mailto:Priya.S@Acme.in?subject=x">mail</a> careers@acme.in, rohit [at] acme [dot] in, icon@2x.png,
              u003cfoo@acme.in "email":"ops@acme.in" support@sub.acme.in ceo@gmail.com hr(at)acme.in'''
    got = extract_emails(html, "acme.in")
    emails = [e.email for e in got]
    assert emails[0] == "priya.s@acme.in" and got[0].how == "mailto"
    assert set(emails) == {"priya.s@acme.in", "careers@acme.in", "ops@acme.in", "support@sub.acme.in", "rohit@acme.in", "hr@acme.in"}
    assert "icon@2x.png" not in emails and "ceo@gmail.com" not in emails
    assert is_generic("careers@acme.in") and is_generic("hr@acme.in") and not is_generic("priya.s@acme.in")
    assert is_free_mail("ceo@gmail.com") and not is_free_mail("x@acme.in")


def test_homepage_name_score_requires_the_core_name():
    from enricher.resolve.domain import core_name, name_score

    assert core_name("Acme Labs Private Limited") == "Acme"  # generic suffixes (Labs, Technologies, Pvt Ltd) are stripped
    assert name_score("Razorpay", "Razorpay - Best Payment Solution for Online Payments India") == 100
    assert name_score("Ripik.ai", "Ripik AI: Computer Vision AI Platform") >= 90
    assert name_score("Kailash Labs", "kailashlabs") >= 90
    assert name_score("Hope Behind Tails Foundation", "Hope") < 80
    assert name_score("Women First India Foundation", "Women.com - The Women Portal") < 80
    assert name_score("Groot Institute Of Technology", "Groot") < 80
    assert name_score("Soket AI", "Soket AI – Frontier AI for mission-critical work") == 100
    assert name_score("ISB", "İşbank | Türkiye İş Bankası") < 80
    assert name_score("Zenith", "zenithbank") < 80
    assert name_score("Zenith", "Zenith Bank Plc") == 100   # whole word: a real match the classifier must judge
    assert name_score("Acme Labs", "acmelabs") == 100
    assert name_score("Acme", "acmetech") >= 90
    assert name_score("Razorpay", "Razor Pay - payments") >= 90
