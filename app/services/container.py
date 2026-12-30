"""Process-wide collaborators, created once at startup and injected (never module globals)."""

from dataclasses import dataclass

from kenya_case_research.ports import Clock, ModelClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.services.advancer import RunAdvancer
from app.services.corpus import JudgmentStore
from app.services.corpus_admin import UploadLimits
from app.services.events import RunEventReader, StreamConfig
from app.services.runs import ServiceConfig
from app.services.sweeper import Sweeper
from app.services.views import SourceFactory


@dataclass
class Services:
    sessions: "sessionmaker[Session] | None"
    clock: Clock
    source_for: SourceFactory
    model: ModelClient | None
    advancer: RunAdvancer | None
    sweeper: Sweeper | None
    service_cfg: ServiceConfig
    stream_cfg: StreamConfig
    upload_limits: UploadLimits
    judgments: JudgmentStore | None = None
    events: RunEventReader | None = None
    engine: Engine | None = None  # set when this process created the engine (disposed on exit)
