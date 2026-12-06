"""
Akima GitHub Module — обёртка над GitHub REST API (GET-only).

Токен: переменная окружения GITHUB_TOKEN (fine-grained PAT, read user + repos).
Пользователь по умолчанию: GITHUB_USER, иначе 2sweetheart2.
Ничего не мутирует, только чтение.

Проверка: python github_module.py
"""

import base64
import binascii
import sys
import time
from typing import Optional
from urllib.parse import quote

import requests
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


class GitHubAPIError(RuntimeError):
    """Safe, human-readable GitHub API error."""


class GitHubModule:
    name = "github"
    """Клиент GitHub API только для чтения; ошибки запросов не пробрасываются из публичных методов."""

    def __init__(self, config):
        self.user = config.github_username
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        token = config.github_token
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    @staticmethod
    def _error_text(exc: Exception) -> str:
        # Do not include request headers or token in the error text.
        text = str(exc).strip() or exc.__class__.__name__
        return text[:500]

    def _get(self, url: str, params: Optional[dict] = None):
        """GET with limited retries for transient network/server errors."""
        max_attempts = 3
        retry_statuses = {429, 500, 502, 503, 504}

        for attempt in range(max_attempts):
            try:
                resp = self.session.get(url, params=params, timeout=(5, 20))
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt + 1 < max_attempts:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise GitHubAPIError(
                    f"Сетевая ошибка GitHub после {max_attempts} попыток: "
                    f"{exc.__class__.__name__}"
                ) from None
            except requests.RequestException as exc:
                raise GitHubAPIError(
                    f"Ошибка HTTP-клиента: {exc.__class__.__name__}"
                ) from None

            if resp.status_code in retry_statuses and attempt + 1 < max_attempts:
                # Respect Retry-After when valid, but cap waiting time.
                try:
                    wait = min(max(float(resp.headers.get("Retry-After", "0")), 0), 3)
                except (TypeError, ValueError):
                    wait = 0
                time.sleep(wait or 0.5 * (attempt + 1))
                continue

            if resp.status_code >= 400:
                try:
                    payload = resp.json()
                    detail = payload.get("message", "Неизвестная ошибка API") if isinstance(payload,
                                                                                            dict) else "Неожиданный ответ API"
                except ValueError:
                    detail = "GitHub вернул не-JSON ответ"

                if resp.status_code == 401:
                    hint = "Проверь GITHUB_TOKEN: токен отсутствует, неверен или истёк."
                elif resp.status_code == 403:
                    hint = "Проверь права токена, одобрение организации и лимит запросов GitHub."
                elif resp.status_code == 404:
                    hint = "Репозиторий/пользователь не найден или у токена нет доступа."
                elif resp.status_code == 429:
                    hint = "Превышен лимит запросов GitHub; попробуй позже."
                else:
                    hint = "Проверь параметры запроса и доступность GitHub API."

                raise GitHubAPIError(
                    f"GitHub API HTTP {resp.status_code}: {detail}. {hint}"
                )

            try:
                return resp.json()
            except ValueError:
                raise GitHubAPIError("GitHub API вернул некорректный JSON.") from None

        raise GitHubAPIError("Запрос к GitHub не выполнен после повторных попыток.")

    @staticmethod
    def _repo_model(r: dict) -> GitHubRepo:
        return GitHubRepo(
            name=str(r.get("name") or ""),
            description=r.get("description"),
            language=r.get("language"),
            stars=int(r.get("stargazers_count") or 0),
            forks=int(r.get("forks_count") or 0),
            fork=bool(r.get("fork", False)),
            updated=str(r.get("updated_at") or ""),
            url=str(r.get("html_url") or ""),
        )

    def _fetch_repos(self, endpoint: str, params: dict) -> list[dict]:
        """Получить все страницы репозиториев GitHub."""
        repos = []
        page = 1

        while True:
            query = {**params, "per_page": 100, "page": page}
            chunk = self._get(f"{GITHUB_API}{endpoint}", params=query)

            if not chunk:
                break

            repos.extend(chunk)

            if len(chunk) < 100:
                break

            page += 1

        return repos

    def list_repos(
            self,
            user: Optional[str] = None,
            include_forks: bool = True,
    ) -> GitHubRepoList:
        """With user: repositories for that login. Without user: all repos accessible to token."""
        try:
            if user:
                # GitHub lists public repos for arbitrary users; private repos are only
                # visible if the authenticated account has access and the endpoint allows it.
                endpoint = f"/users/{quote(user.strip(), safe='')}/repos"
                params = {"type": "all", "sort": "updated", "direction": "desc"}
            else:
                endpoint = "/user/repos"
                params = {
                    "visibility": "all",
                    "affiliation": "owner,collaborator,organization_member",
                    "sort": "updated",
                    "direction": "desc",
                }

            raw_repos = self._fetch_repos(endpoint, params)
            if not include_forks:
                raw_repos = [r for r in raw_repos if not r.get("fork", False)]
            items = [self._repo_model(r) for r in raw_repos]
            return GitHubRepoList(repos=items, count=len(items))
        except Exception as exc:
            return GitHubRepoList(
                repos=[],
                count=0,
                error=f"Не удалось получить репозитории: {self._error_text(exc)}",
            )

    def repo_info(self, repo: str, user: Optional[str] = None) -> GitHubRepoInfo:
        owner = user or self.user
        full_name = f"{owner}/{repo}"
        try:
            r = self._get(f"{GITHUB_API}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}")
            if not isinstance(r, dict):
                raise GitHubAPIError("GitHub API вернул неожиданный формат репозитория.")
            lic = r.get("license") or {}
            return GitHubRepoInfo(
                full_name=str(r.get("full_name") or full_name),
                description=r.get("description"),
                language=r.get("language"),
                stars=int(r.get("stargazers_count") or 0),
                forks=int(r.get("forks_count") or 0),
                open_issues=int(r.get("open_issues_count") or 0),
                default_branch=str(r.get("default_branch") or ""),
                license=lic.get("spdx_id") if isinstance(lic, dict) else None,
                created=str(r.get("created_at") or ""),
                updated=str(r.get("updated_at") or ""),
                url=str(r.get("html_url") or ""),
            )
        except Exception as exc:
            return GitHubRepoInfo(full_name=full_name, error=f"Не удалось получить информацию: {self._error_text(exc)}")

    def repo_languages(self, repo: str, user: Optional[str] = None) -> GitHubLanguages:
        owner = user or self.user
        full_name = f"{owner}/{repo}"
        try:
            data = self._get(f"{GITHUB_API}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/languages")
            if not isinstance(data, dict):
                raise GitHubAPIError("GitHub API вернул неожиданный формат языков.")
            languages = {str(k): int(v) for k, v in data.items() if isinstance(v, (int, float))}
            return GitHubLanguages(repo=full_name, languages=languages)
        except Exception as exc:
            return GitHubLanguages(repo=full_name, error=f"Не удалось получить языки: {self._error_text(exc)}")

    def get_readme(self, repo: str, user: Optional[str] = None) -> GitHubReadme:
        owner = user or self.user
        full_name = f"{owner}/{repo}"
        try:
            data = self._get(f"{GITHUB_API}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/readme")
            if not isinstance(data, dict):
                raise GitHubAPIError("GitHub API вернул неожиданный формат README.")
            encoded = data.get("content") or ""
            content = base64.b64decode(encoded).decode("utf-8", errors="replace") if encoded else ""
            return GitHubReadme(repo=full_name, content=content)
        except (binascii.Error, ValueError) as exc:
            return GitHubReadme(repo=full_name, error=f"Не удалось декодировать README: {self._error_text(exc)}")
        except Exception as exc:
            return GitHubReadme(repo=full_name, error=f"Не удалось получить README: {self._error_text(exc)}")

    def get_file(
            self,
            repo: str,
            path: str,
            branch: Optional[str] = None,
            user: Optional[str] = None,
    ) -> GitHubFile:
        owner = user or self.user
        full_name = f"{owner}/{repo}"
        try:
            safe_path = quote(path.strip("/"), safe="/")
            url = f"{GITHUB_API}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/contents/{safe_path}"
            data = self._get(url, params={"ref": branch} if branch else None)
            if isinstance(data, list):
                content = "\n".join(
                    f"{str(item.get('type', 'item')):5s} {item.get('name', '')}"
                    for item in data if isinstance(item, dict)
                )
            elif isinstance(data, dict) and data.get("encoding") == "base64":
                encoded = data.get("content") or ""
                content = base64.b64decode(encoded).decode("utf-8", errors="replace") if encoded else ""
            elif isinstance(data, dict):
                content = str(data.get("content") or "")
            else:
                raise GitHubAPIError("GitHub API вернул неожиданный формат файла/каталога.")
            return GitHubFile(repo=full_name, path=path, content=content)
        except (binascii.Error, ValueError) as exc:
            return GitHubFile(repo=full_name, path=path, error=f"Не удалось декодировать файл: {self._error_text(exc)}")
        except Exception as exc:
            return GitHubFile(repo=full_name, path=path, error=f"Не удалось получить файл: {self._error_text(exc)}")

    def recent_commits(
            self,
            repo: str,
            limit: int = 10,
            user: Optional[str] = None,
    ) -> GitHubCommitList:
        owner = user or self.user
        full_name = f"{owner}/{repo}"
        try:
            safe_limit = max(1, min(int(limit), 100))
            data = self._get(
                f"{GITHUB_API}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/commits",
                params={"per_page": safe_limit},
            )
            if not isinstance(data, list):
                raise GitHubAPIError("GitHub API вернул неожиданный формат коммитов.")
            commits = []
            for c in data:
                if not isinstance(c, dict):
                    continue
                commit = c.get("commit") or {}
                author_data = commit.get("author") or {}
                message = str(commit.get("message") or "").splitlines()
                commits.append(GitHubCommit(
                    sha=str(c.get("sha") or "")[:7],
                    author=str(author_data.get("name") or "Unknown"),
                    date=str(author_data.get("date") or ""),
                    message=message[0] if message else "",
                ))
            return GitHubCommitList(repo=full_name, commits=commits, count=len(commits))
        except Exception as exc:
            return GitHubCommitList(repo=full_name, error=f"Не удалось получить коммиты: {self._error_text(exc)}")

    from langchain_core.tools import StructuredTool

    def get_tools(self) -> list[StructuredTool]:
        """Expose safe methods as LangChain tools."""
        return [
            StructuredTool.from_function(
                func=self.list_repos,
                name="github_list_repos",
                description="Получить репозитории пользователя или все репозитории, доступные токену. Проверяй поле error.",
            ),
            StructuredTool.from_function(
                func=self.repo_info,
                name="github_repo_info",
                description="Получить информацию о репозитории. Проверяй поле error.",
            ),
            StructuredTool.from_function(
                func=self.repo_languages,
                name="github_repo_languages",
                description="Получить языки репозитория. Проверяй поле error.",
            ),
            StructuredTool.from_function(
                func=self.get_readme,
                name="github_readme",
                description="Получить README репозитория. Проверяй поле error.",
            ),
            StructuredTool.from_function(
                func=self.get_file,
                name="github_file",
                description="Получить файл или список содержимого каталога. Проверяй поле error.",
            ),
            StructuredTool.from_function(
                func=self.recent_commits,
                name="github_commits",
                description="Получить последние коммиты. Проверяй поле error.",
            ),
        ]

    def prompt_block(self) -> str:
        return """
## GitHubModule

- Для списка репозиториев используй github_list_repos.
- Для информации о репозитории используй github_repo_info.
- Для языков программирования используй github_repo_languages.
- Для чтения README используй github_readme.
- Для чтения файлов и просмотра директорий используй github_file.
- Для истории коммитов используй github_commits.
- Если пользователь не указал владельца репозитория, используй
  пользователя по умолчанию.
- Если нужны данные конкретного репозитория, сначала выясни его имя
  через github_list_repos, если оно неизвестно.
- Не выдумывай данные GitHub. Если инструмент вернул ошибку,
  сообщи об этом пользователю.
"""

    @staticmethod
    def is_enabled(config) -> bool:
        return config.enable_github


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
