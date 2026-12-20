from __future__ import annotations

from pathlib import Path

_ARCHIVE_ENDINGS = (
    ".zip",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tbz2",
    ".tbz",
    ".tar.xz",
    ".txz",
)


def source_includes_zip(source: object) -> bool:
    return any(
        str(pattern).replace("\\", "/").lower().rstrip("/").endswith(_ARCHIVE_ENDINGS)
        for pattern in getattr(source, "include", ()) or ()
    )


TEXT_EXTENSIONS = {
    ".md", ".mdx", ".markdown", ".txt", ".rst", ".adoc", ".org", ".tex",
    ".html", ".xml",
    ".json", ".jsonc", ".json5", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".properties", ".tf", ".tfvars", ".hcl",
    ".proto", ".graphql", ".gql", ".sql", ".prisma",
    ".py", ".pyi", ".pyx", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
    ".mts", ".cts", ".vue", ".svelte", ".css", ".scss", ".sass", ".less",
    ".rb", ".rake", ".gemspec", ".php", ".lua", ".pl", ".pm", ".r", ".jl",
    ".go", ".rs", ".java", ".kt", ".kts", ".scala", ".groovy", ".gradle",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".cs", ".fs", ".vb",
    ".swift", ".m", ".mm", ".dart", ".zig", ".nim", ".sol",
    ".hs", ".ml", ".mli", ".clj", ".cljs", ".ex", ".exs", ".erl", ".hrl", ".elm",
    ".sh", ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd", ".cmake",
    ".mk", ".patch", ".diff",
    ".csv", ".tsv", ".ipynb", ".log",
}  # fmt: skip

CODE_LANGUAGES: dict[str, str] = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".vue": "javascript", ".svelte": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript",
    ".cts": "typescript",
    ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".scala": "scala",
    ".groovy": "groovy", ".gradle": "groovy",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hpp": "cpp", ".hh": "cpp", ".m": "objc", ".mm": "objc",
    ".cs": "csharp", ".rb": "ruby", ".rake": "ruby", ".gemspec": "ruby",
    ".php": "php", ".swift": "swift", ".dart": "dart", ".zig": "zig",
    ".hs": "haskell", ".ex": "elixir", ".exs": "elixir", ".erl": "erlang",
    ".hrl": "erlang",
    ".clj": "clojure", ".cljs": "clojure", ".lua": "lua",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell", ".proto": "protobuf",
}  # fmt: skip

TEXT_FILENAMES = frozenset(
    {
        "dockerfile", "containerfile", "makefile", "gnumakefile", "rakefile",
        "gemfile", "podfile", "procfile", "jenkinsfile", "vagrantfile",
        "justfile", "brewfile", "caddyfile", "codeowners", "license",
        "licence", "notice", "authors", "contributing", "changelog",
        ".gitignore", ".gitattributes", ".dockerignore", ".editorconfig",
        ".prettierrc", ".eslintrc", ".babelrc", ".nvmrc", ".tool-versions",
    }
)  # fmt: skip


def is_text_file(path: Path | str) -> bool:
    candidate = Path(path)
    return candidate.suffix.lower() in TEXT_EXTENSIONS or candidate.name.lower() in TEXT_FILENAMES


DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".pptx", ".xlsx", ".doc", ".rtf", ".epub"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}


MEMORY_ARTIFACT_TYPE = "memory_record"

ARTIFACT_TYPES = frozenset(
    {"file", "markdown_note", "document", "artifact_record", MEMORY_ARTIFACT_TYPE}
)


def artifact_type(path: Path, source_type: str | None = None) -> str:
    if source_type == "artifact":
        return "artifact_record"
    if source_type == "memory":
        return MEMORY_ARTIFACT_TYPE
    if path.suffix.lower() == ".md":
        return "markdown_note"
    if path.suffix.lower() in DOCUMENT_EXTENSIONS:
        return "document"
    if path.suffix.lower() in IMAGE_EXTENSIONS:
        return "image"
    if path.suffix.lower() in AUDIO_EXTENSIONS:
        return "audio"
    return "file"


OPT_IN_TEXT_EXTENSIONS = frozenset({".html", ".xml", ".patch", ".diff"})


UPPERCASE_SPELLINGS: dict[str, str] = {".r": ".R", ".c": ".C", ".h": ".H"}


def suffix_globs(suffix: str) -> tuple[str, ...]:
    spellings = dict.fromkeys((suffix, UPPERCASE_SPELLINGS.get(suffix, suffix)))
    return tuple(f"**/*{spelling}" for spelling in spellings)


def default_include_globs() -> tuple[str, ...]:
    return (
        *(
            glob
            for suffix in sorted(TEXT_EXTENSIONS - OPT_IN_TEXT_EXTENSIONS)
            for glob in suffix_globs(suffix)
        ),
        *(
            f"**/{spelling}"
            for name in sorted(TEXT_FILENAMES)
            for spelling in dict.fromkeys((name, name.capitalize(), name.upper()))
        ),
    )
