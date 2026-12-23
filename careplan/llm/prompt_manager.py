import hashlib
from dataclasses import dataclass
from pathlib import Path
from string import Template

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


class PromptError(Exception):
    """A prompt version or a template variable is missing."""


@dataclass(frozen=True)
class RenderedPrompt:
    system: str
    user: str
    version: str  # e.g. "v1-3f9a1c2b"; store this with the output


class PromptManager:
    def __init__(self, active_versions, prompts_dir=PROMPTS_DIR):
        self.active_versions = active_versions  # e.g. {"care_plan": "v1"}
        self.prompts_dir = Path(prompts_dir)

    def available_versions(self, name):
        return sorted(p.name for p in (self.prompts_dir / name).glob("v*"))

    def load(self, name, version=None):
        """Return (system_text, user_text, version_id) for one version."""
        version = version or self.active_versions.get(name)
        available = self.available_versions(name)
        if version not in available:
            raise PromptError(
                f"Prompt {name!r} has no version {version!r}. Available: {available}"
            )
        folder = self.prompts_dir / name / version
        system = (folder / "system.txt").read_text(encoding="utf-8")
        user = (folder / "user.txt").read_text(encoding="utf-8")
        digest = hashlib.sha256(f"{system}\0{user}".encode()).hexdigest()[:8]
        return system, user, f"{version}-{digest}"

    def render(self, name, variables, version=None):
        """Fill in the templates. Uses the active version unless one is given."""
        system, user, version_id = self.load(name, version)
        try:
            return RenderedPrompt(
                system=Template(system).substitute(variables),
                user=Template(user).substitute(variables),
                version=version_id,
            )
        except KeyError as exc:
            raise PromptError(
                f"Prompt {name}/{version_id} needs variable {exc}, which was not provided"
            ) from exc
