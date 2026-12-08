from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class Settings:
    data_dir: Path
    upload_mb: int = 50
    job_seconds: float = 115
    llm_enabled: bool = False
    llm_base_url: str = ''
    llm_json_mode: bool = False
    llm_model: str = ''
    llm_api_key: str = field(default='', repr=False)

    kappa_enabled: bool = False
    kappa_base_url: str = 'https://kappa.nsu.ru:8061'
    kappa_dataset_id: int | None = None

    def __post_init__(self) -> None:
        if self.kappa_enabled:
            base = self.kappa_base_url.rstrip('/')
            url = urlsplit(base)
            if (url.scheme != 'https' or not url.hostname or url.username or url.password
                    or url.path or url.query or url.fragment or '?' in base or '#' in base
                    or any(c.isspace() for c in base)):
                raise ValueError('KAPPA_BASE_URL must be an HTTPS API gateway without a path or credentials.')
            base = f'https://{url.netloc.lower()}'
            object.__setattr__(self, 'kappa_base_url', base)
        if self.kappa_dataset_id is not None and not 0 < self.kappa_dataset_id < 2**31:
            raise ValueError('KAPPA_DATASET_ID must be a positive dataset ID.')

    @classmethod
    def from_env(cls) -> 'Settings':
        enabled = os.getenv('LLM_ENABLED', 'false').strip().lower() in {'true', '1'}
        dataset_id = os.getenv('KAPPA_DATASET_ID', '').strip()
        result = cls(
            data_dir=Path(os.getenv('DATA_DIR', './data')).resolve(), llm_enabled=enabled,
            llm_base_url=os.getenv('LLM_BASE_URL', '').strip(), llm_model=os.getenv('LLM_MODEL', '').strip(),
            llm_api_key=os.getenv('LLM_API_KEY', ''),
            kappa_enabled=os.getenv('KAPPA_ENABLED', 'false').strip().lower() in {'true', '1'},
            kappa_base_url=os.getenv('KAPPA_BASE_URL', 'https://kappa.nsu.ru:8061').strip(),
            kappa_dataset_id=int(dataset_id) if dataset_id else None,
            llm_json_mode=os.getenv('LLM_JSON_MODE', 'false').strip().lower() in {'true', '1'},
        )
        if enabled:
            url = urlsplit(result.llm_base_url)
            if (url.scheme not in {'http', 'https'} or not url.hostname or not result.llm_model
                    or url.username or url.password or url.query or url.fragment):
                raise ValueError('Set a valid LLM_BASE_URL and LLM_MODEL to enable image analysis.')
        return result

    @property
    def max_bytes(self) -> int:
        return self.upload_mb * 1_000_000
