from datetime import datetime
import re

from sqlalchemy.orm import Session

from . import models
from .integrations import GitHubClient, LLMClient, extract_json_object
from .prompts import CHAT_PROMPT, MODEL1_PROMPT, MODEL2_PROMPT


CS210_TEAMS: list[tuple[str, str]] = [
    ("Verity", "https://github.com/cs210/NVIDIA-ADR-1"),
    ("United Nations", "https://github.com/cs210/NVIDIA-ADR-2"),
    ("Code-Fu Pandas", "https://github.com/cs210/NVIDIA-ADR-3"),
    ("The Dropouts", "https://github.com/cs210/NVIDIA-CLS-1"),
    ("The Thinkers", "https://github.com/cs210/NVIDIA-CLS-2"),
    ("YAMI", "https://github.com/cs210/AAM-1"),
    ("Monet's Minions", "https://github.com/cs210/AAM-2"),
    ("Clair Bears", "https://github.com/cs210/CLAIR"),
    ("BORN SaaSy", "https://github.com/cs210/UNUSUAL-1"),
    ("The Unusual Group", "https://github.com/cs210/UNUSUAL-2"),
    ("Project Invariant", "https://github.com/cs210/UNUSUAL-3"),
]


def seed_team_if_empty(db: Session) -> None:
    if db.query(models.Team).count() > 0:
        return

    team = models.Team(
        name="Team Alpha",
        repo_url="https://github.com/psf/requests",
        prd_text=(
            "P0: user authentication, assignment upload, grading pipeline. "
            "P1: analytics dashboard and instructor filtering controls."
        ),
        model2_summary=(
            "The project has moved from setup into feature implementation, with clear progress "
            "on core grading workflow and assignment handling."
        ),
        model2_recommendations=(
            "Prioritize P0 completeness by hardening submission and grading paths. "
            "Then focus P1 by improving dashboard analytics and report filtering UX."
        ),
    )
    db.add(team)
    db.flush()

    reports = [
        models.PRReport(
            team_id=team.id,
            pr_number=12,
            title="Implement upload endpoint for assignments",
            author="jay",
            labels="backend,p0",
            summary="Adds API endpoint and file handling for assignment uploads used by grading.",
            score=5,
            created_at=datetime(2026, 2, 21, 10, 15),
        ),
        models.PRReport(
            team_id=team.id,
            pr_number=17,
            title="Add basic dashboard cards",
            author="majd",
            labels="frontend,p1",
            summary="Introduces dashboard cards for summary metrics and instructor-facing status.",
            score=4,
            created_at=datetime(2026, 2, 24, 9, 20),
        ),
        models.PRReport(
            team_id=team.id,
            pr_number=19,
            title="Refactor grading service and tests",
            author="brian",
            labels="backend,tests,p0",
            summary="Improves grading service organization and adds tests for common paths.",
            score=6,
            created_at=datetime(2026, 2, 27, 14, 40),
        ),
    ]

    for report in reports:
        db.add(report)
        db.add(models.UserPreference(team_id=team.id, username=report.author, visible=True))

    db.commit()


def recompute_team_summary(db: Session, team: models.Team) -> None:
    visible_reports = [r for r in team.pr_reports if r.visible and is_user_visible(team, r.author)]
    if not visible_reports:
        team.model2_summary = "No visible PR reports are currently selected for this team."
        team.model2_recommendations = (
            "Unhide reports or users to view progress trends and P0/P1 recommendations."
        )
        team.updated_at = datetime.utcnow()
        db.commit()
        return

    llm = LLMClient()
    summaries_text = "\n\n".join(
        [
            f"PR #{r.pr_number} by {r.author} ({r.score}/6): {r.summary}"
            for r in sorted(visible_reports, key=lambda x: x.created_at)
        ]
    )
    prompt = MODEL2_PROMPT.format(prd=team.prd_text, summaries=summaries_text)
    model2_text = llm.chat(prompt).strip()
    if model2_text:
        parts = [part.strip() for part in model2_text.split("\n\n") if part.strip()]
        if len(parts) >= 2:
            summary = parts[0]
            team.model2_recommendations = parts[1]
        else:
            summary = model2_text
            team.model2_recommendations = (
                "Complete remaining P0 functionality first, then prioritize highest-impact P1 items."
            )
    else:
        avg_score = sum(r.score for r in visible_reports) / len(visible_reports)
        summary = (
            f"The team has {len(visible_reports)} visible PR reports with an average score of "
            f"{avg_score:.1f}/6. Recent work trends toward core feature implementation and integration."
        )
        team.model2_recommendations = (
            "Finish remaining P0 workflow gaps end-to-end and verify stability. "
            "Then advance P1 by improving instructor controls and project insight reporting."
        )
    team.model2_summary = summary
    team.updated_at = datetime.utcnow()
    db.commit()


def is_user_visible(team: models.Team, username: str) -> bool:
    pref = next((p for p in team.user_preferences if p.username == username), None)
    return True if pref is None else pref.visible


def _extract_diff_paths(pr_diff: str) -> list[str]:
    paths: list[str] = []
    for line in pr_diff.splitlines():
        if not line.startswith("diff --git "):
            continue
        parts = line.split()
        if len(parts) >= 4 and parts[3].startswith("b/"):
            paths.append(parts[3][2:])
    return list(dict.fromkeys(paths))


def _diff_line_stats(pr_diff: str) -> tuple[int, int]:
    added = 0
    removed = 0
    for line in pr_diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def _top_areas(paths: list[str]) -> list[str]:
    areas: dict[str, int] = {}
    for path in paths:
        first = path.split("/", 1)[0] if "/" in path else path
        key = first.lower()
        areas[key] = areas.get(key, 0) + 1
    sorted_areas = sorted(areas.items(), key=lambda item: item[1], reverse=True)
    return [name for name, _ in sorted_areas[:3]]


def _find_prd_focus(prd_text: str, title: str, body: str) -> str:
    text = f"{title} {body}".lower()
    candidates = [seg.strip() for seg in re.split(r"[.\n]", prd_text) if seg.strip()]
    best = ""
    best_score = -1
    for candidate in candidates[:30]:
        words = [w.lower() for w in re.findall(r"[a-zA-Z]{4,}", candidate)]
        score = sum(1 for w in words if w in text)
        if score > best_score:
            best = candidate
            best_score = score
    return best[:140] if best else "the team PRD goals"


def _fallback_score_and_summary(team: models.Team, pr_title: str, pr_body: str, pr_diff: str) -> tuple[int, str]:
    text = f"{pr_title}\n{pr_body}\n{pr_diff}".lower()
    prd_words = [w.lower() for w in team.prd_text.split() if len(w) > 4][:40]
    overlap = sum(1 for w in prd_words if w in text)
    paths = _extract_diff_paths(pr_diff)
    added, removed = _diff_line_stats(pr_diff)
    areas = _top_areas(paths)
    focus = _find_prd_focus(team.prd_text, pr_title, pr_body)

    core_hits = sum(
        1
        for area in areas
        if area in {"src", "app", "server", "components", "services", "models", "backend", "frontend"}
    )
    relevance = 2 if overlap >= 4 or core_hits >= 1 else (1 if overlap >= 1 else 0)
    substantive = 2 if (added + removed) >= 220 or len(paths) >= 6 else (1 if (added + removed) >= 40 else 0)
    quality = 2 if "test" in text or any("test" in p.lower() for p in paths) else 1
    score = max(0, min(6, relevance + substantive + quality))

    if paths:
        sample_files = ", ".join(paths[:2])
        area_text = ", ".join(areas) if areas else "project files"
        summary = (
            f"This PR updates {len(paths)} file(s) across {area_text}, including {sample_files}. "
            f"Estimated diff size is +{added}/-{removed} lines. "
            f"It most likely contributes to {focus}."
        )
    else:
        merge_like = pr_title.lower().startswith("merge pull request")
        if merge_like:
            summary = (
                "This appears to be a merge PR with little direct code diff in the fetched patch, "
                "so impact is inferred from the merged branch context and PR title."
            )
        else:
            summary = (
                f"This PR centers on '{pr_title}' with limited visible diff detail. "
                f"It appears related to {focus} based on title/body context."
            )
    return score, summary


def _grade_pr(team: models.Team, pr_number: int, title: str, author: str, labels: str, body: str, diff: str) -> tuple[int, str]:
    llm = LLMClient()
    prompt = MODEL1_PROMPT.format(
        prd=team.prd_text,
        pr_number=pr_number,
        title=title,
        author=author,
        labels=labels or "none",
        body=body or "",
        diff=diff or "",
    )
    response = llm.chat(prompt).strip()
    data = extract_json_object(response) if response else None
    if data and isinstance(data.get("score"), int) and isinstance(data.get("summary"), str):
        score = max(0, min(6, int(data["score"])))
        return score, data["summary"].strip()
    return _fallback_score_and_summary(team, title, body or "", diff or "")


def run_force_refresh(db: Session, team: models.Team) -> None:
    github = GitHubClient()
    prs = github.list_pull_requests(team.repo_url)
    for pr in prs:
        labels_csv = ",".join(pr.labels)
        score, summary = _grade_pr(
            team=team,
            pr_number=pr.number,
            title=pr.title,
            author=pr.author,
            labels=labels_csv,
            body=pr.body,
            diff=pr.diff,
        )
        existing = (
            db.query(models.PRReport)
            .filter(models.PRReport.team_id == team.id, models.PRReport.pr_number == pr.number)
            .first()
        )
        if existing:
            existing.title = pr.title
            existing.author = pr.author
            existing.labels = labels_csv
            existing.summary = summary
            existing.score = score
        else:
            db.add(
                models.PRReport(
                    team_id=team.id,
                    pr_number=pr.number,
                    title=pr.title or f"PR #{pr.number}",
                    author=pr.author,
                    labels=labels_csv,
                    summary=summary,
                    score=score,
                )
            )
    db.commit()
    db.refresh(team)
    recompute_team_summary(db, team)


def chat_more(team: models.Team, question: str) -> str:
    llm = LLMClient()
    prompt = CHAT_PROMPT.format(
        context=(
            f"PRD:\n{team.prd_text}\n\n"
            f"Overall summary:\n{team.model2_summary}\n\n"
            f"P0/P1 recommendations:\n{team.model2_recommendations}"
        ),
        question=question,
    )
    answer = llm.chat(prompt).strip()
    if answer:
        return answer
    return (
        f"Question: {question}\n\n"
        f"Current progress context: {team.model2_summary}\n\n"
        f"Suggested focus based on P0/P1: {team.model2_recommendations}"
    )


def import_cs210_teams(db: Session) -> dict[str, int]:
    existing = {
        (team.name.strip().lower(), team.repo_url.strip().lower())
        for team in db.query(models.Team).all()
    }
    added = 0
    skipped = 0
    for name, repo_url in CS210_TEAMS:
        key = (name.strip().lower(), repo_url.strip().lower())
        if key in existing:
            skipped += 1
            continue
        db.add(models.Team(name=name, repo_url=repo_url, prd_text=""))
        existing.add(key)
        added += 1
    db.commit()
    return {"added": added, "skipped": skipped}
