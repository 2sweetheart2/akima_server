"""
Akima GitHub Module — обёртка над GitHub REST API (GET-only).

Токен: переменная окружения GITHUB_TOKEN (fine-grained PAT, read user + repos).
Пользователь по умолчанию: GITHUB_USER, иначе 2sweetheart2.
Ничего не мутирует, только чтение.

Проверка: python github_module.py
"""

import base64
import os
import sys
from typing import Optional

import requests



from typing import Optional

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field


class GitHubRepo(BaseModel):
    name: str = Field(description="Название репозитория")
    description: Optional[str] = Field(description="Описание репозитория")
    language: Optional[str] = Field(description="Основной язык программирования")
    stars: int = Field(description="Количество звёзд")
    forks: int = Field(description="Количество форков")
    fork: bool = Field(description="Является ли репозиторий форком")
    updated: str = Field(description="Дата последнего обновления")
    url: str = Field(description="URL репозитория на GitHub")


class GitHubRepoList(BaseModel):
    repos: list[GitHubRepo] = Field(description="Список репозиториев")
    count: int = Field(description="Количество репозиториев")


class GitHubRepoInfo(BaseModel):
    full_name: str = Field(description="Полное имя owner/repo")
    description: Optional[str] = Field(description="Описание репозитория")
    language: Optional[str] = Field(description="Основной язык программирования")
    stars: int = Field(description="Количество звёзд")
    forks: int = Field(description="Количество форков")
    open_issues: int = Field(description="Количество открытых issues")
    default_branch: str = Field(description="Ветка по умолчанию")
    license: Optional[str] = Field(description="SPDX ID лицензии")
    created: str = Field(description="Дата создания")
    updated: str = Field(description="Дата последнего обновления")
    url: str = Field(description="URL репозитория")


class GitHubLanguages(BaseModel):
    repo: str = Field(description="Имя репозитория")
    languages: dict[str, int] = Field(
        description="Языки программирования и количество байт кода на каждом"
    )


class GitHubReadme(BaseModel):
    repo: str = Field(description="Имя репозитория")
    content: str = Field(description="Полный текст README")


class GitHubFile(BaseModel):
    repo: str = Field(description="Имя репозитория")
    path: str = Field(description="Путь к файлу или каталогу")
    content: str = Field(
        description="Содержимое файла или список элементов каталога"
    )


class GitHubCommit(BaseModel):
    sha: str = Field(description="Короткий SHA коммита")
    author: str = Field(description="Автор коммита")
    date: str = Field(description="Дата коммита")
    message: str = Field(description="Сообщение коммита")


class GitHubCommitList(BaseModel):
    repo: str = Field(description="Имя репозитория")
    commits: list[GitHubCommit] = Field(description="Последние коммиты")
    count: int = Field(description="Количество коммитов")


GITHUB_API = "https://api.github.com"


class GitHubModule:
    """Клиент GitHub API только для чтения."""

    def __init__(self, user: Optional[str] = None, token: Optional[str] = None):
        self.user = user or os.environ.get("GITHUB_USER", "2sweetheart2")
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        token = token or os.environ.get("GITHUB_TOKEN")
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    def _get(self, url: str, params: Optional[dict] = None):
        resp = self.session.get(url, params=params, timeout=15)
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("message", resp.text)
            except ValueError:
                detail = resp.text
            raise RuntimeError(f"GitHub API {resp.status_code}: {detail}")
        return resp.json()

    def list_repos(
            self,
            user: Optional[str] = None,
            include_forks: bool = True,
    ) -> GitHubRepoList:
        username = user or self.user
        repos, page = [], 1

        while True:
            chunk = self._get(
                f"{GITHUB_API}/users/{username}/repos",
                params={
                    "per_page": 100,
                    "page": page,
                    "sort": "updated",
                },
            )
            if not chunk:
                break

            repos.extend(chunk)
            page += 1

        if not include_forks:
            repos = [r for r in repos if not r.get("fork")]

        items = [
            GitHubRepo(
                name=r["name"],
                description=r.get("description"),
                language=r.get("language"),
                stars=r["stargazers_count"],
                forks=r["forks_count"],
                fork=r.get("fork", False),
                updated=r["updated_at"],
                url=r["html_url"],
            )
            for r in repos
        ]

        return GitHubRepoList(repos=items, count=len(items))

    def repo_info(
            self,
            repo: str,
            user: Optional[str] = None,
    ) -> GitHubRepoInfo:
        username = user or self.user
        r = self._get(f"{GITHUB_API}/repos/{username}/{repo}")

        return GitHubRepoInfo(
            full_name=r["full_name"],
            description=r.get("description"),
            language=r.get("language"),
            stars=r["stargazers_count"],
            forks=r["forks_count"],
            open_issues=r["open_issues_count"],
            default_branch=r["default_branch"],
            license=(r.get("license") or {}).get("spdx_id"),
            created=r["created_at"],
            updated=r["updated_at"],
            url=r["html_url"],
        )

    def repo_languages(
            self,
            repo: str,
            user: Optional[str] = None,
    ) -> GitHubLanguages:
        username = user or self.user
        data = self._get(
            f"{GITHUB_API}/repos/{username}/{repo}/languages"
        )

        return GitHubLanguages(
            repo=f"{username}/{repo}",
            languages=data,
        )

    def get_readme(
            self,
            repo: str,
            user: Optional[str] = None,
    ) -> GitHubReadme:
        username = user or self.user
        data = self._get(
            f"{GITHUB_API}/repos/{username}/{repo}/readme"
        )

        content = base64.b64decode(
            data["content"]
        ).decode("utf-8", errors="replace")

        return GitHubReadme(
            repo=f"{username}/{repo}",
            content=content,
        )

    def get_file(
            self,
            repo: str,
            path: str,
            branch: Optional[str] = None,
            user: Optional[str] = None,
    ) -> GitHubFile:
        username = user or self.user
        params = {"ref": branch} if branch else None

        data = self._get(
            f"{GITHUB_API}/repos/{username}/{repo}/contents/{path}",
            params=params,
        )

        if isinstance(data, list):
            content = "\n".join(
                f"{item['type']:5s} {item['name']}"
                for item in data
            )
        elif data.get("encoding") == "base64":
            content = base64.b64decode(
                data["content"]
            ).decode("utf-8", errors="replace")
        else:
            content = data.get("content", "")

        return GitHubFile(
            repo=f"{username}/{repo}",
            path=path,
            content=content,
        )

    def recent_commits(
            self,
            repo: str,
            limit: int = 10,
            user: Optional[str] = None,
    ) -> GitHubCommitList:
        username = user or self.user

        data = self._get(
            f"{GITHUB_API}/repos/{username}/{repo}/commits",
            params={"per_page": max(1, min(limit, 100))},
        )

        commits = [
            GitHubCommit(
                sha=c["sha"][:7],
                author=(
                    c.get("commit", {})
                        .get("author", {})
                        .get("name", "Unknown")
                ),
                date=(
                    c.get("commit", {})
                        .get("author", {})
                        .get("date", "")
                ),
                message=(
                    c.get("commit", {})
                        .get("message", "")
                        .splitlines()[0]
                ),
            )
            for c in data
        ]

        return GitHubCommitList(
            repo=f"{username}/{repo}",
            commits=commits,
            count=len(commits),
        )

    from langchain_core.tools import StructuredTool

    def tools(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(
                func=self.list_repos,
                name="github_list_repos",
                description=(
                    "Получить список репозиториев GitHub пользователя. "
                    "Используй include_forks=False, чтобы исключить форки."
                ),
            ),
            StructuredTool.from_function(
                func=self.repo_info,
                name="github_repo_info",
                description=(
                    "Получить информацию о репозитории: описание, язык, "
                    "звёзды, форки, issues, лицензию и основную ветку."
                ),
            ),
            StructuredTool.from_function(
                func=self.repo_languages,
                name="github_repo_languages",
                description="Получить языки программирования репозитория и количество байтов каждого языка.",
            ),
            StructuredTool.from_function(
                func=self.get_readme,
                name="github_readme",
                description="Получить содержимое README репозитория.",
            ),
            StructuredTool.from_function(
                func=self.get_file,
                name="github_file",
                description="Получить содержимое файла или список файлов в директории репозитория. Можно указать branch.",
            ),
            StructuredTool.from_function(
                func=self.recent_commits,
                name="github_commits",
                description="Получить последние коммиты репозитория: автор, дата, SHA и сообщение.",
            ),
        ]


if __name__ == "__main__":
    gh = GitHubModule()
    print(f"GitHub user: {gh.user}")
    print(f"Token: {'yes' if gh.session.headers.get('Authorization') else 'no'}")
    print("-" * 60)

    try:
        repos_result = gh.list_repos(include_forks=False)
        repos = repos_result.repos

        print(f"[list_repos] {repos_result.count} repos:")
        for r in repos:
            print(
                f"  {r.name:20s} {r.language or '-':10s} "
                f"*{r.stars} F{r.forks}  {r.description or ''}"
            )
    except Exception as e:
        print(f"[list_repos] FAILED: {e}")
        sys.exit(1)

    if repos:
        target = repos[0].name
        print("-" * 60)

        try:
            info = gh.repo_info(target)
            print(
                f"[repo_info] {target}: "
                f"branch={info.default_branch}, "
                f"license={info.license}, "
                f"updated={info.updated}"
            )
        except Exception as e:
            print(f"[repo_info] FAILED: {e}")

        try:
            langs = gh.repo_languages(target)
            print(f"[repo_languages] {target}: {langs.languages}")
        except Exception as e:
            print(f"[repo_languages] FAILED: {e}")

        try:
            readme = gh.get_readme(target)
            content = readme.content
            first_line = content.splitlines()[0] if content else "empty"

            print(
                f"[get_readme] {target}: "
                f"{len(content)} chars, first line: {first_line}"
            )
        except Exception as e:
            print(f"[get_readme] FAILED: {e}")

        try:
            commits_result = gh.recent_commits(target, limit=3)
            print(f"[recent_commits] {target}:")

            for c in commits_result.commits:
                print(
                    f"  {c.sha} {c.date} "
                    f"{c.author}: {c.message}"
                )
        except Exception as e:
            print(f"[recent_commits] FAILED: {e}")

        try:
            listing = gh.get_file(target, ".")
            print(f"[get_file] {target}/:")
            print(listing.content)
        except Exception as e:
            print(f"[get_file] FAILED: {e}")

    print("-" * 60)
    print("Done.")
