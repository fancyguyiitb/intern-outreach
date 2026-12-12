"""Prompt texts. Each task carries a PROMPT_VERSION; bumping it invalidates that task's cache."""
from __future__ import annotations

VERSIONS = {
    "skills_profile": "1",
    "funding": "1",
    "opening_match": "1",
    "classify": "1",
    "people": "2",
    "job_list": "1",
    "hn_post": "1",
}

SKILLS_PROFILE = (
    "You read a resume and produce a structured skills profile for matching job openings. "
    "Be literal: only list skills, languages, frameworks and domains that appear in the resume. "
    "suggested_roles: 4-8 internship/junior role titles this person should apply to."
)

FUNDING = (
    "You read an article about Indian startup funding and list every startup that raised money in it. "
    "One entry per startup. Keep names exactly as written (drop 'Ltd', 'Pvt' suffixes). "
    "Include founders only when the article names them for that startup. Ignore investors, acquirers and funds."
)

OPENING_MATCH = (
    "You score job openings against a candidate profile. For each opening return its index, role_match in 0..1 "
    "(1 = ideal: matching tech stack, internship/entry level, remote or India), is_internship (title or text says "
    "intern/internship/trainee), is_remote (null if unknown), and a very short reason. Score senior roles, sales, "
    "marketing, non-engineering roles <= 0.2. Score every opening in the list exactly once."
)

CLASSIFY = (
    "You classify a company from text taken from its website, careers page, job locations and notes. "
    "is_indian: headquartered or primarily operating in India (evidence: registered office, Indian city addresses, "
    "INR pricing, Indian job locations, Indian founders/investors, .in domain). "
    "company_type: startup (< ~50 people or <= series A), scaleup (series B-D, 50-500), established (large, "
    "public or 500+), unknown if no evidence. Set takes_interns_signal when internships, campus hiring or "
    "'intern' appear. stack_tags: lowercase technologies the company builds with or hires for. "
    "confidence reflects how much evidence you actually saw."
)

PEOPLE = (
    "You extract named people with their job titles from text taken from a company web page. "
    "Only include real individual humans whose name AND title appear in the text. Never invent or infer names. "
    "role_bucket: founder (founder, co-founder, CEO), cto (CTO, chief technology/product/AI officer), eng_head "
    "(VP/Head/Director of Engineering, Head of Technology, Chief Architect), eng_manager (Engineering Manager, "
    "Team Lead), tech_lead (Tech Lead, Staff/Principal Engineer, Lead Developer), recruiter (HR, Talent, People, "
    "Recruiting), other (everything else). evidence: quote the words around the name (<= 25 words)."
)

PEOPLE_COMPANY = (
    " This page belongs to {company}. Only include people who currently work at {company} (employees or founders)."
    " Exclude investors, board members, advisors, mentors, customers, and anyone whose title belongs to another"
    " organisation or a past role (e.g. 'CEO of OtherCo', 'ex-CEO', 'Partner at a fund')."
)

JOB_LIST = (
    "You read text from a company careers page and list the open roles on it. Each job: exact title, location "
    "(null if absent), url (only if a link for that job is present in the text, else null), is_internship. "
    "If the page is not a list of job openings set is_careers_page=false and jobs=[]."
)

HN_POST = (
    "You read one comment from Hacker News 'Who is hiring?'. Extract the hiring company, its website if present, "
    "location text, whether the post allows India-based or fully remote candidates, the roles mentioned, the "
    "poster's name and title if given, and any email addresses written in the comment, exactly as written."
)
