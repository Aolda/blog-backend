import base64
import json
import re
from urllib.parse import quote

import httpx
import yaml
from fastapi import HTTPException

from app.core.config import settings


class PublicationError(Exception):
    pass


def require_publish_settings() -> None:
    if not settings.PUBLISH_GITHUB_TOKEN:
        raise HTTPException(503, "발행용 GitHub 자격증명이 설정되지 않았습니다.")


def render_mdx(snapshot: dict) -> str:
    metadata = {
        "postId": snapshot["id"],
        "title": snapshot["title"],
        "description": snapshot["description"] or "",
        "date": snapshot["date"],
        "tags": snapshot["tags"],
        "authors": snapshot["authors"],
    }
    if snapshot["image"]:
        metadata["image"] = snapshot["image"]
    # JSON scalar/array values are valid YAML and cannot inject frontmatter keys.
    header = "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in metadata.items())
    return f"---\n{header}\n---\n\n{snapshot['content']}\n"


class GitHubPublisher:
    def __init__(self, client=None):
        self.client = client or httpx.Client(
            base_url="https://api.github.com", timeout=20,
            headers={
                "Authorization": f"Bearer {settings.PUBLISH_GITHUB_TOKEN}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2026-03-10",
            },
        )

    def close(self):
        self.client.close()

    def request(self, method, path, **kwargs):
        try:
            response = self.client.request(method, path, **kwargs)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            return data
        except (httpx.HTTPError, ValueError) as exc:
            # Do not return GitHub payloads or credential-bearing request headers.
            raise PublicationError("GitHub 작업에 실패했습니다. 발행 작업을 확인하세요.") from exc

    def prepare(self, job_id: str, slug: str, snapshot: dict) -> str:
        repo = settings.PUBLISH_CONTENT_REPOSITORY
        branch = quote(settings.PUBLISH_CONTENT_BRANCH, safe="")
        base = self.request("GET", f"/repos/{repo}/git/ref/heads/{branch}")["object"]["sha"]
        candidate = f"abs-publish-{job_id}"
        self.request("POST", f"/repos/{repo}/git/refs", json={"ref": f"refs/heads/{candidate}", "sha": base})
        path = f"/repos/{repo}/contents/blog/{slug}.mdx"
        try:
            existing = self.client.get(path, params={"ref": base})
        except httpx.HTTPError as exc:
            raise PublicationError("콘텐츠 파일 확인에 실패했습니다.") from exc
        payload = {
            "branch": candidate,
            "message": f"Publish ABS post {snapshot['id']} ({job_id})",
            "content": base64.b64encode(render_mdx(snapshot).encode()).decode(),
        }
        if existing.status_code == 200:
            try:
                data = existing.json()
                text = base64.b64decode(data["content"]).decode()
                match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, re.S)
                metadata = yaml.safe_load(match[1]) if match else None
                if not isinstance(metadata, dict) or metadata.get("postId") != snapshot["id"]:
                    raise PublicationError("다른 글이 사용하는 공개 주소입니다.")
                payload["sha"] = data["sha"]
            except (ValueError, KeyError, yaml.YAMLError) as exc:
                raise PublicationError("기존 콘텐츠의 식별자를 확인할 수 없습니다.") from exc
        elif existing.status_code != 404:
            raise PublicationError("기존 콘텐츠 조회에 실패했습니다.")
        return self.request("PUT", path, json=payload)["commit"]["sha"]

    def dispatch(self, content_sha: str) -> int:
        repo = settings.PUBLISH_SITE_REPOSITORY
        workflow = quote(settings.PUBLISH_WORKFLOW, safe="")
        data = self.request(
            "POST", f"/repos/{repo}/actions/workflows/{workflow}/dispatches",
            json={"ref": settings.PUBLISH_WORKFLOW_REF, "inputs": {"content_ref": content_sha},
                  "return_run_details": True},
        )
        run_id = data.get("workflow_run_id")
        if not isinstance(run_id, int) or run_id <= 0:
            raise PublicationError("배포 실행 ID를 확인할 수 없습니다.")
        return run_id

    def run(self, run_id: int) -> dict:
        return self.request("GET", f"/repos/{settings.PUBLISH_SITE_REPOSITORY}/actions/runs/{run_id}")

    def promote(self, content_sha: str) -> None:
        repo = settings.PUBLISH_CONTENT_REPOSITORY
        branch = quote(settings.PUBLISH_CONTENT_BRANCH, safe="")
        self.request("PATCH", f"/repos/{repo}/git/refs/heads/{branch}",
                     json={"sha": content_sha, "force": False})


def get_publisher():
    publisher = GitHubPublisher()
    try:
        yield publisher
    finally:
        publisher.close()
