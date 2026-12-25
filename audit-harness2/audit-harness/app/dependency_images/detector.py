from pathlib import Path

from app.dependency_images.models import DependencySpec
from app.security.files import inside


class DependencyDetector:
    PYTHON_REQUIREMENTS = (
        "requirements.txt",
        "backend/requirements.txt",
    )
    PYTHON_PYPROJECT = (
        "pyproject.toml",
        "backend/pyproject.toml",
    )

    def detect(
        self,
        workspace: Path,
        profile: str,
        manifest: str | None = None,
    ) -> DependencySpec | None:
        if profile not in {"python-basic", "custom"}:
            return None
        if manifest:
            path = inside(workspace, workspace / manifest)
            if not path.is_file():
                return None
            if path.name == "pyproject.toml":
                kind = "python-pyproject"
            else:
                kind = "python-requirements"
            return DependencySpec(kind=kind, path=path, relative_path=manifest)
        for relative_path in self.PYTHON_REQUIREMENTS:
            path = inside(workspace, workspace / relative_path)
            if path.is_file():
                return DependencySpec(
                    kind="python-requirements",
                    path=path,
                    relative_path=relative_path,
                )
        for relative_path in self.PYTHON_PYPROJECT:
            path = inside(workspace, workspace / relative_path)
            if path.is_file():
                return DependencySpec(
                    kind="python-pyproject",
                    path=path,
                    relative_path=relative_path,
                )
        return None
