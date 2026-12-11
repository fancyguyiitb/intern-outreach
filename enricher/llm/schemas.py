"""Pydantic output schemas for every LLM call (OpenAI Structured Outputs, strict mode).

Strict mode rules: no field defaults, no dict fields, enums as Literal. Nullable = `X | None`."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

RoleBucket = Literal["founder", "cto", "eng_head", "eng_manager", "tech_lead", "recruiter", "other"]
CompanyType = Literal["startup", "scaleup", "established", "unknown"]


class Project(BaseModel):
    name: str
    stack: list[str]
    one_line: str


class SkillsProfile(BaseModel):
    skills: list[str]
    languages: list[str]
    frameworks: list[str]
    domains: list[str]
    seniority: Literal["student", "intern", "junior", "mid", "senior"]
    projects: list[Project]
    suggested_roles: list[str]
    summary: str = Field(description="Two sentences describing the candidate for a recruiter.")


class FundedStartup(BaseModel):
    name: str
    amount: str | None
    stage: str | None = Field(description="pre-seed, seed, series a, ... or null")
    date: str | None = Field(description="ISO date if stated, else null")
    city: str | None
    sector: str | None
    founders: list[str] = Field(description="Founder names mentioned next to this startup; empty if none.")
    one_line: str


class FundingExtraction(BaseModel):
    startups: list[FundedStartup]


class OpeningMatch(BaseModel):
    index: int = Field(description="Index of the opening in the input list.")
    role_match: float = Field(description="0..1: how well this opening fits the candidate profile.")
    is_internship: bool
    is_remote: bool | None
    reasons: str = Field(description="<= 20 words.")


class OpeningMatchBatch(BaseModel):
    matches: list[OpeningMatch]


class CompanyClassification(BaseModel):
    is_indian: bool = Field(description="Headquartered or primarily operating in India.")
    india_evidence: list[str]
    company_type: CompanyType
    size_hint: str | None = Field(description="e.g. '1-10', '11-50', '51-200', '201-1000', '1000+'")
    funding_stage: str | None
    remote_friendly: bool | None
    takes_interns_signal: bool
    stack_tags: list[str] = Field(description="Lowercase technology tags, e.g. python, aws, llm, react.")
    one_line: str
    confidence: float = Field(description="0..1 overall confidence in this classification.")


class ExtractedPerson(BaseModel):
    full_name: str
    title: str | None
    role_bucket: RoleBucket
    evidence: str = Field(description="The short text on the page that supports name + title.")


class PeopleExtraction(BaseModel):
    people: list[ExtractedPerson]


class ExtractedJob(BaseModel):
    title: str
    location: str | None
    url: str | None
    is_internship: bool


class JobListExtraction(BaseModel):
    jobs: list[ExtractedJob]
    is_careers_page: bool = Field(description="False if this page is not a list of open roles at all.")


class HNPost(BaseModel):
    company: str | None
    website: str | None
    location: str | None
    is_india_or_remote: bool
    roles: list[str]
    contact_name: str | None
    contact_title: str | None
    emails: list[str] = Field(description="Email addresses written in the post, exactly as written.")
