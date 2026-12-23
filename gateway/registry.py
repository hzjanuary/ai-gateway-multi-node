"""Opt-in backend-only hosted provider registry on a private local bind mount."""

import json
import os
import stat
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import Field, SecretStr, TypeAdapter, ValidationError

from gateway.config import ConfigError, Provider, Settings, StrictModel, load_settings, private_read
from gateway.presets import HOSTED, HostedProvider
from gateway.router import Router

providers_adapter = TypeAdapter(list[Provider])


class HostedNodeInput(StrictModel):
    type: HostedProvider
    model: str = Field(min_length=1, max_length=160)
    authorized: bool = False
    billing_approved: bool
    confirm: bool
    api_token: SecretStr | None = Field(default=None, repr=False, min_length=16, max_length=2048)
    forget_key: bool = False
    policy_group: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    fallback_to: list[str] = Field(default_factory=list, max_length=31)
    max_concurrent: int = Field(default=1, ge=1, le=32)
    call_limit: int = Field(default=100, ge=1, le=1000000)
    token_limit: int = Field(default=100000, ge=1, le=100000000)


class Registry:
    def __init__(self, directory: Path, base: Settings, providers: list[Provider]) -> None:
        self.directory = directory
        self.base = base
        self.providers = providers
        if not base.admin_hash:
            raise ConfigError("Managed provider registry requires an admin token")

    @classmethod
    def open(
        cls, directory: Path, base: Settings | None = None, *, settings_dir: Path | None = None
    ) -> "Registry":
        cls.check_directory(directory)
        try:
            providers = providers_adapter.validate_json(
                private_read(directory / "providers.json"), strict=True
            )
        except FileNotFoundError:
            providers = []
        except (ValidationError, OSError, ValueError):
            raise ConfigError("Invalid private provider registry") from None
        if any(p.type not in HOSTED for p in providers):
            raise ConfigError("Managed provider registry accepts only fixed hosted providers")
        base = base or load_settings(settings_dir, external_provider_ids={p.id for p in providers})
        return cls(directory, base, providers)

    @property
    def path(self) -> Path:
        return self.directory / "providers.json"

    @staticmethod
    def check_directory(directory: Path) -> None:
        try:
            info = directory.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
            ):
                raise OSError
        except OSError:
            raise ConfigError("Managed provider directory must be owned and private") from None

    def settings(self, providers: list[Provider]) -> Settings:
        try:
            return Settings.model_validate(
                {**self.base.model_dump(), "providers": [*self.base.providers, *providers]}
            )
        except ValidationError:
            raise ConfigError("Invalid or conflicting provider registry") from None

    def metadata(self) -> list[dict[str, object]]:
        return [
            p.model_dump(exclude={"api_token", "account_id", "endpoint", "allow_private"})
            | {"key_configured": p.api_token is not None}
            for p in self.providers
        ]

    def save(self, router: Router, node_id: str, body: HostedNodeInput) -> None:
        if not body.confirm or not body.billing_approved:
            raise ConfigError("Explicit approval is required")
        current = next((p for p in self.providers if p.id == node_id), None)
        if body.forget_key and (not current or body.authorized or body.api_token is not None):
            raise ConfigError("Only a disabled node can forget a key")
        if current and current.type != body.type:
            raise ConfigError("Existing node type is immutable")
        try:
            provider = Provider.model_validate(
                {
                    **body.model_dump(
                        exclude={"confirm", "billing_approved", "api_token", "forget_key"}
                    ),
                    "id": node_id,
                    "billing": "approved",
                    "endpoint": HOSTED[body.type],
                    "api_token": (
                        None
                        if body.forget_key
                        else (body.api_token or (current.api_token if current else None))
                    ),
                }
            )
        except ValidationError:
            raise ConfigError("Invalid hosted provider settings") from None
        updated = [provider if p.id == node_id else p for p in self.providers]
        if current is None:
            updated.append(provider)
        settings = self.settings(updated)
        self._write(updated)
        self.providers = updated
        router.apply_registry(settings)

    def _write(self, providers: list[Provider]) -> None:
        self.check_directory(self.directory)
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.directory, prefix=".registry-", delete=False
            ) as handle:
                temporary = Path(handle.name)
                # tempfile creates the file with 0600. This private, backend-only
                # bind mount is the one deliberate plaintext serialization boundary.
                values = [
                    p.model_dump(mode="json", exclude={"api_token"})
                    | {"api_token": p.api_token.get_secret_value() if p.api_token else None}
                    for p in providers
                ]
                json.dump(values, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except OSError:
            raise ConfigError("Failed to save private provider registry") from None
        finally:
            if temporary:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)
