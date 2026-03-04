import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


def _http_json(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 45,
) -> Any:
    body = None
    req_headers = headers or {}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = Request(url=url, method=method, headers=req_headers, data=body)
    with urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _http_text(
    method: str, url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 45
) -> str:
    req = Request(url=url, method=method, headers=headers or {})
    with urlopen(req, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="ignore")


def parse_github_repo(repo_url: str) -> tuple[str, str]:
    parsed = urlparse(repo_url)
    if parsed.netloc != "github.com":
        raise ValueError("Only github.com repo URLs are supported")
    path = parsed.path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = path.split("/")
    if len(parts) < 2:
        raise ValueError("Repo URL must look like https://github.com/<owner>/<repo>")
    return parts[0], parts[1]


@dataclass
class GitHubPR:
    number: int
    title: str
    body: str
    author: str
    labels: list[str]
    html_url: str
    created_at: str
    updated_at: str
    diff: str


class GitHubClient:
    def __init__(self) -> None:
        self.token = os.getenv("GITHUB_TOKEN", "").strip()
        self.max_prs = int(os.getenv("MAX_PRS_PER_TEAM", "40"))

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "cs210-autograder",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def list_pull_requests(self, repo_url: str) -> list[GitHubPR]:
        owner, repo = parse_github_repo(repo_url)
        query = urlencode(
            {
                "state": "all",
                "sort": "updated",
                "direction": "desc",
                "per_page": self.max_prs,
            }
        )
        url = f"https://api.github.com/repos/{owner}/{repo}/pulls?{query}"
        try:
            data = _http_json("GET", url, headers=self._headers())
        except HTTPError as exc:
            if exc.code == 404:
                if self.token:
                    raise RuntimeError(
                        "GitHub repository not found or token lacks access. "
                        "Verify repo URL and token permissions."
                    ) from exc
                raise RuntimeError(
                    "GitHub repository not accessible. CS210 repos are often private; "
                    "add GITHUB_TOKEN in backend/.env and restart the server."
                ) from exc
            if exc.code == 403:
                raise RuntimeError(
                    "GitHub API access denied or rate-limited. Add GITHUB_TOKEN in backend/.env."
                ) from exc
            raise RuntimeError(f"GitHub PR fetch failed: HTTP {exc.code}") from exc
        except URLError as exc:
            raise RuntimeError(f"GitHub network error: {exc.reason}") from exc

        prs: list[GitHubPR] = []
        for item in data:
            diff_url = item.get("diff_url", "")
            diff = ""
            if diff_url:
                try:
                    diff = _http_text("GET", diff_url, headers={"User-Agent": "cs210-autograder"})
                except (HTTPError, URLError):
                    diff = ""

            prs.append(
                GitHubPR(
                    number=item["number"],
                    title=item.get("title", ""),
                    body=item.get("body", "") or "",
                    author=(item.get("user") or {}).get("login", "unknown"),
                    labels=[lab.get("name", "") for lab in item.get("labels", []) if lab.get("name")],
                    html_url=item.get("html_url", ""),
                    created_at=item.get("created_at", ""),
                    updated_at=item.get("updated_at", ""),
                    diff=diff[:120000],  # keep prompt size bounded
                )
            )
        return prs


class LLMClient:
    def __init__(self) -> None:
        self.provider = os.getenv("LLM_PROVIDER", "auto").strip().lower()
        self.openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        self.openrouter_model = os.getenv(
            "OPENROUTER_MODEL", "meta-llama/llama-3.1-8b-instruct:free"
        ).strip()
        self.ollama_url = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
        self.ollama_model = os.getenv("OLLAMA_MODEL", "llama3.1")

    def _choose_provider(self) -> str:
        if self.provider in {"openrouter", "ollama", "heuristic"}:
            return self.provider
        if self.openrouter_key:
            return "openrouter"
        return "ollama"

    def _chat_openrouter(self, prompt: str) -> str:
        payload = {
            "model": self.openrouter_model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }
        headers = {"Authorization": f"Bearer {self.openrouter_key}"}
        response = _http_json(
            "POST",
            "https://openrouter.ai/api/v1/chat/completions",
            headers=headers,
            payload=payload,
        )
        return response["choices"][0]["message"]["content"]

    def _chat_ollama(self, prompt: str) -> str:
        payload = {
            "model": self.ollama_model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        response = _http_json("POST", f"{self.ollama_url}/api/chat", payload=payload)
        return response.get("message", {}).get("content", "")

    def chat(self, prompt: str) -> str:
        provider = self._choose_provider()
        try:
            if provider == "openrouter":
                return self._chat_openrouter(prompt)
            if provider == "ollama":
                return self._chat_ollama(prompt)
            return ""
        except Exception:
            return ""


def extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
