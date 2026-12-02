import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from backend.app.domains.jobs.matcher import normalize_skill_name
from backend.app.domains.skills.models import SkillNode

GIT_COMMIT_PROGRESS_DELTA = 3

_SENSITIVE_FILENAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(^|/)\.env(\.|$)", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx)$", re.IGNORECASE),
    re.compile(r"(^|/)(credentials|secret|token).*\.json$", re.IGNORECASE),
)

_SECRET_VALUE_PATTERN = re.compile(
    r"(AIza[0-9A-Za-z_-]{20,}|ghp_[0-9A-Za-z]{20,}|sk-[0-9A-Za-z]{16,}|"
    r"(?:API_KEY|SECRET|TOKEN|PASSWORD)\s*=\s*\S+)",
    re.IGNORECASE,
)

_EXTENSION_SKILL_MAP: dict[str, tuple[str, ...]] = {
    ".py": ("python",),
    ".ts": ("typescript",),
    ".tsx": ("typescript", "react"),
    ".js": ("javascript",),
    ".jsx": ("javascript", "react"),
    ".sql": ("sql",),
    ".rs": ("rust",),
    ".go": ("go",),
    ".cpp": ("c++",),
    ".cc": ("c++",),
    ".cxx": ("c++",),
    ".hpp": ("c++",),
    ".sh": ("linux",),
}

_PATH_KEYWORD_SKILL_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dockerfile", ("docker",)),
    ("docker-compose", ("docker",)),
    (".github/workflows", ("ci/cd",)),
    ("next.config", ("next.js", "react")),
    ("migrations/", ("sql",)),
    ("alembic", ("sql",)),
    ("test_", ("pytest",)),
    ("_test.py", ("pytest",)),
    ("tests/", ("pytest",)),
)


@dataclass(frozen=True)
class GitCommitRecord:
    """Normalized commit metadata extracted from a local Git repository."""

    repo_name: str
    repo_path: str
    commit_hash: str
    author: str
    committed_at: datetime
    subject: str
    changed_files: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GitScanOutcome:
    """Result of scanning local Git repository roots."""

    scanned_repos: int
    commits: list[GitCommitRecord]
    errors: list[str] = field(default_factory=list)


class GitScanner(Protocol):
    """Protocol for local or mock Git repository telemetry scanners."""

    def scan(self, roots: list[Path], max_commits: int = 100) -> GitScanOutcome:
        """Scan the given repository roots and return extracted commit records."""
        ...


def _is_sensitive_path(file_path: str) -> bool:
    """Return True if a file path refers to secrets or environment files."""
    normalized = file_path.replace("\\", "/").strip()
    return any(pattern.search(normalized) for pattern in _SENSITIVE_FILENAME_PATTERNS)


def sanitize_commit_subject(subject: str) -> str:
    """Redact accidental secret-like values from commit subjects."""
    cleaned = " ".join(subject.strip().split())
    return _SECRET_VALUE_PATTERN.sub("[REDACTED]", cleaned)


def _parse_git_log_output(repo: Path, raw_output: str) -> list[GitCommitRecord]:
    """Parse structured `git log --name-only` output into GitCommitRecord objects."""
    records: list[GitCommitRecord] = []
    blocks = raw_output.split("__COMMIT__\x1f")
    for block in blocks:
        stripped = block.strip()
        if not stripped:
            continue
        lines = stripped.splitlines()
        header = lines[0]
        parts = header.split("\x1f", maxsplit=3)
        if len(parts) < 4:
            continue
        commit_hash, author, committed_iso, subject = parts
        try:
            committed_dt = datetime.fromisoformat(committed_iso.strip())
            if committed_dt.tzinfo is None:
                committed_dt = committed_dt.replace(tzinfo=UTC)
            else:
                committed_dt = committed_dt.astimezone(UTC)
        except ValueError:
            committed_dt = datetime.now(UTC)

        changed_files = [
            line.strip()
            for line in lines[1:]
            if line.strip() and not _is_sensitive_path(line.strip())
        ]
        records.append(
            GitCommitRecord(
                repo_name=repo.name or str(repo),
                repo_path=str(repo),
                commit_hash=commit_hash.strip(),
                author=author.strip(),
                committed_at=committed_dt,
                subject=sanitize_commit_subject(subject),
                changed_files=changed_files,
            )
        )
    return records


class LocalGitScanner:
    """Safely scans local Git repositories using `git log` metadata only."""

    def __init__(self, timeout_seconds: int = 15) -> None:
        self.timeout_seconds = timeout_seconds

    def scan(self, roots: list[Path], max_commits: int = 100) -> GitScanOutcome:
        """Scan configured repository paths, skipping missing or non-Git paths cleanly."""
        bounded_commits = max(1, min(500, max_commits))
        commits: list[GitCommitRecord] = []
        errors: list[str] = []
        scanned_repos = 0
        seen_paths: set[Path] = set()

        for root in roots:
            resolved = root.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)

            if not resolved.exists() or not resolved.is_dir():
                errors.append(f"Skipped missing or non-directory path: {resolved}")
                continue

            try:
                probe = subprocess.run(
                    ["git", "-C", str(resolved), "rev-parse", "--is-inside-work-tree"],
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(f"Failed to probe Git repo {resolved}: {exc}")
                continue

            if probe.returncode != 0 or probe.stdout.strip().lower() != "true":
                errors.append(f"Skipped non-Git repository: {resolved}")
                continue

            scanned_repos += 1
            try:
                log_proc = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(resolved),
                        "log",
                        f"-n{bounded_commits}",
                        "--name-only",
                        "--pretty=format:__COMMIT__%x1f%H%x1f%an%x1f%aI%x1f%s",
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(f"Failed reading git log for {resolved}: {exc}")
                continue

            if log_proc.returncode != 0:
                stderr = log_proc.stderr.strip()
                if "does not have any commits yet" in stderr.lower():
                    continue
                errors.append(f"Git log error in {resolved}: {stderr or 'unknown error'}")
                continue

            commits.extend(_parse_git_log_output(resolved, log_proc.stdout))

        return GitScanOutcome(
            scanned_repos=scanned_repos,
            commits=commits,
            errors=errors,
        )


def infer_commit_skill_tokens(commit: GitCommitRecord) -> set[str]:
    """Infer normalized lowercase skill tokens from commit extensions and file paths."""
    tokens: set[str] = set()
    for rel_path in commit.changed_files:
        if _is_sensitive_path(rel_path):
            continue
        lower_path = rel_path.replace("\\", "/").lower()
        suffix = Path(lower_path).suffix
        for skill_tok in _EXTENSION_SKILL_MAP.get(suffix, ()):
            tokens.add(skill_tok)
        for keyword, mapped_skills in _PATH_KEYWORD_SKILL_MAP:
            if keyword in lower_path:
                tokens.update(mapped_skills)
    return tokens


def match_commit_to_skills(
    commit: GitCommitRecord,
    skill_nodes: list[SkillNode],
) -> list[SkillNode]:
    """Return tracked SkillNodes matching a commit's message, file paths, or languages."""
    inferred_tokens = infer_commit_skill_tokens(commit)
    safe_files = [f for f in commit.changed_files if not _is_sensitive_path(f)]
    searchable_text = " ".join([commit.subject, *safe_files])

    matched: list[SkillNode] = []
    for node in skill_nodes:
        canonical = normalize_skill_name(node.name).lower()
        raw_lower = node.name.strip().lower()
        if canonical in inferred_tokens or raw_lower in inferred_tokens:
            matched.append(node)
            continue

        terms = {node.name.strip(), normalize_skill_name(node.name)}
        for term in terms:
            if not term:
                continue
            pattern = rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])"
            if re.search(pattern, searchable_text, flags=re.IGNORECASE):
                matched.append(node)
                break
    return matched


def extract_logged_git_hashes(summaries: list[str]) -> set[str]:
    """Extract previously recorded commit hashes from `[git:<hash>]` tags."""
    hashes: set[str] = set()
    for summary in summaries:
        for match in re.findall(r"\[git:([^\]]+)\]", summary):
            hashes.add(match.strip().lower())
    return hashes


def format_git_evidence_summary(commit: GitCommitRecord) -> str:
    """Build a bounded, secret-safe SkillProgressLog summary tagged with commit hash."""
    safe_subject = sanitize_commit_subject(commit.subject) or "code commit"
    raw = f"[git:{commit.commit_hash}] {commit.repo_name}: {safe_subject}"
    return raw[:500]
