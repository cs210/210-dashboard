from datetime import datetime

from pydantic import BaseModel


class TeamCreate(BaseModel):
    name: str
    repo_url: str


class TeamOut(BaseModel):
    id: int
    name: str
    repo_url: str
    nightly_enabled: bool

    class Config:
        from_attributes = True


class TeamUpdatePRD(BaseModel):
    prd_text: str


class TeamToggleNightly(BaseModel):
    enabled: bool


class PRReportOut(BaseModel):
    id: int
    pr_number: int
    title: str
    author: str
    labels: str
    summary: str
    score: int
    visible: bool
    created_at: datetime

    class Config:
        from_attributes = True


class TeamDashboard(BaseModel):
    team: TeamOut
    prd_text: str
    overall_summary: str
    p0_p1_recommendations: str
    reports: list[PRReportOut]
    hidden_users: list[str]


class ReportVisibilityUpdate(BaseModel):
    visible: bool


class UserVisibilityUpdate(BaseModel):
    visible: bool


class ForceRefreshRequest(BaseModel):
    team_id: int
    mode: str = "force"


class ChatRequest(BaseModel):
    question: str


class ChatResponse(BaseModel):
    answer: str
