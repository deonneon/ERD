import os
import time
import math
from datetime import datetime
from dateutil import parser as dtparse

from dotenv import load_dotenv
import requests
from sqlalchemy import (
    create_engine, String, Integer, BigInteger, DateTime, Text, Boolean,
    ForeignKey, JSON, UniqueConstraint, Index
)
from sqlalchemy.orm import declarative_base, relationship, Session, Mapped, mapped_column
from sqlalchemy.dialects.postgresql import JSONB
from tqdm import tqdm

# ---------------- Env & Config ----------------
load_dotenv()

JIRA_BASE = os.getenv("JIRA_BASE_URL", "").rstrip("/")
JIRA_USERNAME = os.getenv("JIRA_USERNAME")
JIRA_PASSWORD = os.getenv("JIRA_PASSWORD")
JIRA_PAT = os.getenv("JIRA_PAT")  # if provided, we use Bearer instead of Basic
PG_DSN = os.getenv("PG_DSN")
JQL = os.getenv("JIRA_JQL")  # optional
SINCE_UPDATED_AT = os.getenv("SINCE_UPDATED_AT")  # optional ISO8601

assert JIRA_BASE and PG_DSN, "Missing env vars. Require JIRA_BASE_URL and PG_DSN. Provide auth via JIRA_PAT or JIRA_USERNAME/JIRA_PASSWORD."

# ---------------- SQLAlchemy Models ----------------
Base = declarative_base()

class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    key: Mapped[str] = mapped_column(String, unique=True, index=True)
    name: Mapped[str] = mapped_column(String)

class User(Base):
    __tablename__ = "users"
    # Jira Server typically uses 'name' or 'key' (strings) to identify users
    account_id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

class IssueType(Base):
    __tablename__ = "issue_types"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, index=True)
    subtask: Mapped[bool] = mapped_column(Boolean, default=False)

class Status(Base):
    __tablename__ = "statuses"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, index=True)
    status_category: Mapped[str] = mapped_column(String, nullable=True)

class Priority(Base):
    __tablename__ = "priorities"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, index=True)

class Issue(Base):
    __tablename__ = "issues"
    id: Mapped[str] = mapped_column(String, primary_key=True)   # issue.id (string for portability)
    key: Mapped[str] = mapped_column(String, unique=True, index=True)
    project_id: Mapped[str] = mapped_column(String, ForeignKey("projects.id", ondelete="SET NULL"), index=True)
    issue_type_id: Mapped[str] = mapped_column(String, ForeignKey("issue_types.id", ondelete="SET NULL"), index=True)
    priority_id: Mapped[str] = mapped_column(String, ForeignKey("priorities.id", ondelete="SET NULL"), index=True, nullable=True)
    status_id: Mapped[str] = mapped_column(String, ForeignKey("statuses.id", ondelete="SET NULL"), index=True)
    reporter_id: Mapped[str] = mapped_column(String, ForeignKey("users.account_id", ondelete="SET NULL"), index=True, nullable=True)
    assignee_id: Mapped[str] = mapped_column(String, ForeignKey("users.account_id", ondelete="SET NULL"), index=True, nullable=True)
    parent_issue_id: Mapped[str] = mapped_column(String, ForeignKey("issues.id", ondelete="SET NULL"), nullable=True, index=True)

    summary: Mapped[str] = mapped_column(Text)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    custom_fields: Mapped[dict] = mapped_column(JSONB, default=dict)

    project: Mapped[Project] = relationship()
    issue_type: Mapped[IssueType] = relationship()
    priority: Mapped[Priority] = relationship()
    status: Mapped[Status] = relationship()
    reporter: Mapped[User] = relationship(foreign_keys=[reporter_id])
    assignee: Mapped[User] = relationship(foreign_keys=[assignee_id])

Index("ix_issues_project_type_status", Issue.project_id, Issue.issue_type_id, Issue.status_id)

class IssueLink(Base):
    __tablename__ = "issue_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_issue_id: Mapped[str] = mapped_column(String, ForeignKey("issues.id", ondelete="CASCADE"), index=True)
    link_type: Mapped[str] = mapped_column(String)
    target_issue_id: Mapped[str] = mapped_column(String, ForeignKey("issues.id", ondelete="CASCADE"), index=True)
    direction: Mapped[str] = mapped_column(String)  # outward | inward

    __table_args__ = (UniqueConstraint("source_issue_id", "link_type", "target_issue_id", name="uq_issue_link"),)

class Worklog(Base):
    __tablename__ = "worklogs"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    issue_id: Mapped[str] = mapped_column(String, ForeignKey("issues.id", ondelete="CASCADE"), index=True)
    author_id: Mapped[str] = mapped_column(String, ForeignKey("users.account_id", ondelete="SET NULL"), index=True, nullable=True)
    time_spent_seconds: Mapped[int] = mapped_column(Integer)
    started: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

class Comment(Base):
    __tablename__ = "comments"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    issue_id: Mapped[str] = mapped_column(String, ForeignKey("issues.id", ondelete="CASCADE"), index=True)
    author_id: Mapped[str] = mapped_column(String, ForeignKey("users.account_id", ondelete="SET NULL"), index=True, nullable=True)
    body: Mapped[str] = mapped_column(Text)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

# ---------------- HTTP helpers (Jira Server v2) ----------------
S = requests.Session()
S.headers.update({"Accept": "application/json"})

if JIRA_PAT:
    # Personal Access Token (if supported/enabled)
    S.headers.update({"Authorization": f"Bearer {JIRA_PAT}"})
elif JIRA_USERNAME and JIRA_PASSWORD:
    S.auth = (JIRA_USERNAME, JIRA_PASSWORD)
else:
    raise SystemExit("Provide either JIRA_PAT or JIRA_USERNAME+JIRA_PASSWORD for authentication.")

RATE_SLEEP = 0.25

def get(url, params=None):
    while True:
        r = S.get(url, params=params, timeout=60)
        if r.status_code == 429:
            time.sleep(2)
            continue
        r.raise_for_status()
        return r.json()

# ---------------- Upsert & helpers ----------------
from sqlalchemy.exc import IntegrityError

def upsert(session: Session, obj):
    session.merge(obj)

def ensure_user(session: Session, user_obj):
    if not user_obj:
        return None
    # Jira Server user object typically has 'name' (username) and 'displayName'
    account_id = user_obj.get("name") or user_obj.get("key") or user_obj.get("accountId")
    if not account_id:
        return None
    upsert(session, User(
        account_id=str(account_id),
        display_name=user_obj.get("displayName") or user_obj.get("display_name") or "",
        active=user_obj.get("active", True),
    ))
    return str(account_id)

# ---------------- Fetchers (v2 endpoints) ----------------
def fetch_projects(session: Session):
    data = get(f"{JIRA_BASE}/rest/api/2/project")
    for p in data:
        upsert(session, Project(id=str(p.get("id")), key=p.get("key"), name=p.get("name")))

def fetch_issue_types(session: Session):
    data = get(f"{JIRA_BASE}/rest/api/2/issuetype")
    for it in data:
        upsert(session, IssueType(id=str(it.get("id")), name=it.get("name"), subtask=it.get("subtask", False)))

def fetch_statuses(session: Session):
    data = get(f"{JIRA_BASE}/rest/api/2/status")
    for st in data:
        cat = (st.get("statusCategory") or {}).get("name")
        upsert(session, Status(id=str(st.get("id")), name=st.get("name"), status_category=cat))

def fetch_priorities(session: Session):
    data = get(f"{JIRA_BASE}/rest/api/2/priority")
    for pr in data:
        upsert(session, Priority(id=str(pr.get("id")), name=pr.get("name")))

def jql_with_since():
    parts = []
    if JQL:
        parts.append(f"({JQL})")
    if SINCE_UPDATED_AT:
        parts.append(f'updated >= "{SINCE_UPDATED_AT}"')
    return " AND ".join(parts) if parts else None

def fetch_issues(session: Session):
    fields = [
        "summary","project","issuetype","priority","status",
        "reporter","assignee","parent","created","updated","issuetype"
    ]
    jql = jql_with_since()
    start_at = 0
    max_results = 200  # Server typically allows up to 1000, keep moderate
    # discover total
    meta = get(f"{JIRA_BASE}/rest/api/2/search", params={"jql": jql, "maxResults": 0})
    total = meta.get("total", 0)
    pbar = tqdm(total=total, desc="Issues")

    while True:
        resp = get(f"{JIRA_BASE}/rest/api/2/search", params={
            "jql": jql,
            "startAt": start_at,
            "maxResults": max_results,
            "fields": ",".join(fields)
        })
        issues = resp.get("issues", [])
        if not issues:
            break

        for it in issues:
            iid = str(it.get("id"))
            key = it.get("key")
            f = it.get("fields") or {}

            proj = f.get("project") or {}
            isuetype = f.get("issuetype") or {}
            prio = f.get("priority") or {}
            status = f.get("status") or {}

            project_id = str(proj.get("id")) if proj else None
            issue_type_id = str(isuetype.get("id")) if isuetype else None
            priority_id = str(prio.get("id")) if prio else None
            status_id = str(status.get("id")) if status else None

            reporter_id = ensure_user(session, f.get("reporter"))
            assignee_id = ensure_user(session, f.get("assignee"))

            parent_issue_id = None
            if f.get("parent"):
                parent_issue_id = str(f["parent"]["id"])

            created = dtparse.parse(f["created"])
            updated = dtparse.parse(f["updated"])

            # keep non-modeled fields (custom fields) in JSONB
            keep_keys = {"summary","project","issuetype","priority","status","reporter","assignee","parent","created","updated"}
            leftovers = {k:v for k,v in f.items() if k not in keep_keys and v not in (None, [], {})}

            upsert(session, Issue(
                id=iid, key=key,
                project_id=project_id,
                issue_type_id=issue_type_id,
                priority_id=priority_id,
                status_id=status_id,
                reporter_id=reporter_id,
                assignee_id=assignee_id,
                parent_issue_id=parent_issue_id,
                summary=f.get("summary") or "",
                created=created,
                updated=updated,
                custom_fields=leftovers
            ))

            # Related entities
            sync_issue_links(session, iid)
            sync_worklogs(session, iid)
            sync_comments(session, iid)

            pbar.update(1)
            time.sleep(RATE_SLEEP)

        start_at += len(issues)
    pbar.close()

def sync_issue_links(session: Session, issue_id: str):
    data = get(f"{JIRA_BASE}/rest/api/2/issue/{issue_id}", params={"fields":"issuelinks"})
    links = ((data.get("fields") or {}).get("issuelinks")) or []
    for ln in links:
        ltype = (ln.get("type") or {}).get("name") or "link"
        if "outwardIssue" in ln:
            target = ln["outwardIssue"]["id"]
            upsert(session, IssueLink(source_issue_id=issue_id, link_type=ltype, target_issue_id=str(target), direction="outward"))
        if "inwardIssue" in ln:
            src = ln["inwardIssue"]["id"]
            upsert(session, IssueLink(source_issue_id=str(src), link_type=ltype, target_issue_id=issue_id, direction="inward"))

def sync_worklogs(session: Session, issue_id: str):
    data = get(f"{JIRA_BASE}/rest/api/2/issue/{issue_id}/worklog")
    worklogs = data.get("worklogs", []) if isinstance(data, dict) else []
    for wl in worklogs:
        wid = str(wl.get("id"))
        author_id = ensure_user(session, wl.get("author"))
        started_raw = wl.get("started")
        updated_raw = wl.get("updated") or started_raw
        upsert(session, Worklog(
            id=wid,
            issue_id=issue_id,
            author_id=author_id,
            time_spent_seconds=int(wl.get("timeSpentSeconds") or 0),
            started=dtparse.parse(started_raw) if started_raw else None,
            updated=dtparse.parse(updated_raw) if updated_raw else None
        ))

def sync_comments(session: Session, issue_id: str):
    start_at = 0
    max_results = 100
    while True:
        data = get(f"{JIRA_BASE}/rest/api/2/issue/{issue_id}/comment", params={"startAt": start_at, "maxResults": max_results})
        comments = data.get("comments", []) if isinstance(data, dict) else []
        for c in comments:
            cid = str(c.get("id"))
            author_id = ensure_user(session, c.get("author"))
            body = c.get("body") or ""
            created_raw = c.get("created")
            updated_raw = c.get("updated") or created_raw

            upsert(session, Comment(
                id=cid,
                issue_id=issue_id,
                author_id=author_id,
                body=body if isinstance(body, str) else str(body),
                created=dtparse.parse(created_raw) if created_raw else None,
                updated=dtparse.parse(updated_raw) if updated_raw else None
            ))
        if len(comments) < max_results:
            break
        start_at += len(comments)
        time.sleep(RATE_SLEEP)

def main():
    engine = create_engine(PG_DSN, future=True)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        # dimensions
        fetch_projects(session)
        fetch_issue_types(session)
        fetch_statuses(session)
        fetch_priorities(session)
        session.commit()

        # facts
        fetch_issues(session)
        session.commit()

    print("Sync complete. Open DBeaver, connect to Postgres, and create an ERD from the tables.")

if __name__ == "__main__":
    main()
