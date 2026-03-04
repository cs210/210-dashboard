from datetime import datetime
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session, joinedload

from . import models, schemas, services
from .database import Base, SessionLocal, engine, get_db

BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

app = FastAPI(title="CS210 Autograder Dashboard")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        services.seed_team_if_empty(db)
        if os.getenv("AUTO_IMPORT_CS210_TEAMS", "true").strip().lower() in {"1", "true", "yes"}:
            services.import_cs210_teams(db)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(BASE_DIR / "templates" / "index.html")


@app.get("/api/teams", response_model=list[schemas.TeamOut])
def list_teams(db: Session = Depends(get_db)):
    return db.query(models.Team).order_by(models.Team.name.asc()).all()


@app.post("/api/teams", response_model=schemas.TeamOut)
def create_team(payload: schemas.TeamCreate, db: Session = Depends(get_db)):
    team = models.Team(name=payload.name, repo_url=payload.repo_url)
    db.add(team)
    db.commit()
    db.refresh(team)
    return team


@app.post("/api/teams/import-cs210")
def import_cs210_teams(db: Session = Depends(get_db)):
    result = services.import_cs210_teams(db)
    return {"status": "ok", **result}


def _get_team_or_404(db: Session, team_id: int) -> models.Team:
    team = (
        db.query(models.Team)
        .options(
            joinedload(models.Team.pr_reports),
            joinedload(models.Team.user_preferences),
        )
        .filter(models.Team.id == team_id)
        .first()
    )
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    return team


@app.get("/api/teams/{team_id}/dashboard", response_model=schemas.TeamDashboard)
def get_dashboard(team_id: int, db: Session = Depends(get_db)):
    team = _get_team_or_404(db, team_id)
    hidden_users = [p.username for p in team.user_preferences if not p.visible]
    sorted_reports = sorted(team.pr_reports, key=lambda r: r.created_at, reverse=True)
    return schemas.TeamDashboard(
        team=team,
        prd_text=team.prd_text,
        overall_summary=team.model2_summary,
        p0_p1_recommendations=team.model2_recommendations,
        reports=sorted_reports,
        hidden_users=hidden_users,
    )


@app.post("/api/teams/{team_id}/prd")
async def upload_prd(
    team_id: int,
    prd_text: str = Form(default=""),
    prd_link: str = Form(default=""),
    file: Optional[UploadFile] = File(default=None),
    db: Session = Depends(get_db),
):
    team = _get_team_or_404(db, team_id)
    prd_link = prd_link.strip()
    has_link = bool(prd_link)
    has_file = file is not None and bool(file.filename)
    if has_link and has_file:
        raise HTTPException(
            status_code=400, detail="Provide either a Google Drive link or a file, not both"
        )
    if not has_link and not has_file and not prd_text.strip():
        raise HTTPException(
            status_code=400, detail="Upload a PRD file or provide a Google Drive link"
        )

    if has_link:
        if "drive.google.com" not in prd_link:
            raise HTTPException(status_code=400, detail="PRD link must be a Google Drive URL")
        text = prd_link
    elif has_file and file is not None:
        file_text = (await file.read()).decode("utf-8", errors="ignore").strip()
        text = file_text or f"uploaded_file:{file.filename}"
    else:
        text = prd_text.strip()

    team.prd_text = text
    team.updated_at = datetime.utcnow()
    db.commit()
    return {"status": "ok"}


@app.patch("/api/reports/{report_id}/visibility")
def update_report_visibility(
    report_id: int, payload: schemas.ReportVisibilityUpdate, db: Session = Depends(get_db)
):
    report = db.query(models.PRReport).filter(models.PRReport.id == report_id).first()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    report.visible = payload.visible
    db.commit()

    team = _get_team_or_404(db, report.team_id)
    services.recompute_team_summary(db, team)
    return {"status": "ok"}


@app.patch("/api/teams/{team_id}/users/{username}/visibility")
def update_user_visibility(
    team_id: int,
    username: str,
    payload: schemas.UserVisibilityUpdate,
    db: Session = Depends(get_db),
):
    team = _get_team_or_404(db, team_id)
    pref = (
        db.query(models.UserPreference)
        .filter(
            models.UserPreference.team_id == team.id,
            models.UserPreference.username == username,
        )
        .first()
    )
    if not pref:
        pref = models.UserPreference(team_id=team.id, username=username, visible=payload.visible)
        db.add(pref)
    else:
        pref.visible = payload.visible
    db.commit()
    team = _get_team_or_404(db, team_id)
    services.recompute_team_summary(db, team)
    return {"status": "ok"}


@app.post("/api/teams/{team_id}/force-refresh")
def force_refresh(team_id: int, db: Session = Depends(get_db)):
    team = _get_team_or_404(db, team_id)
    try:
        services.run_force_refresh(db, team)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok"}


@app.post("/api/nightly-backfill")
def nightly_backfill(db: Session = Depends(get_db)):
    teams = (
        db.query(models.Team)
        .options(joinedload(models.Team.pr_reports), joinedload(models.Team.user_preferences))
        .all()
    )
    refreshed = 0
    for team in teams:
        if not team.nightly_enabled:
            continue
        try:
            services.run_force_refresh(db, team)
        except RuntimeError:
            continue
        refreshed += 1
    return {"status": "ok", "teams_refreshed": refreshed}


@app.patch("/api/teams/{team_id}/nightly")
def toggle_nightly(
    team_id: int, payload: schemas.TeamToggleNightly, db: Session = Depends(get_db)
):
    team = _get_team_or_404(db, team_id)
    team.nightly_enabled = payload.enabled
    team.updated_at = datetime.utcnow()
    db.commit()
    return {"status": "ok"}


@app.post("/api/teams/{team_id}/chat", response_model=schemas.ChatResponse)
def team_chat_more(team_id: int, payload: schemas.ChatRequest, db: Session = Depends(get_db)):
    team = _get_team_or_404(db, team_id)
    answer = services.chat_more(team, payload.question.strip())
    return schemas.ChatResponse(answer=answer)
