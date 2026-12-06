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

    @classmethod
    def from_env(cls) -> 'Settings':
        enabled = os.getenv('LLM_ENABLED', 'false').strip().lower() in {'true', '1'}
        result = cls(
            data_dir=Path(os.getenv('DATA_DIR', './data')).resolve(), llm_enabled=enabled,
            llm_base_url=os.getenv('LLM_BASE_URL', '').strip(), llm_model=os.getenv('LLM_MODEL', '').strip(),
            llm_api_key=os.getenv('LLM_API_KEY', ''),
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
