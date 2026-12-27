from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated, Protocol, cast

from fastapi import Depends, Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from .config import Settings
from .inference import ModelManifest, NewsClient
from .schemas import MarketFeatures, NewsCounts


class PredictionModel(Protocol):
    manifest: ModelManifest

    def predict(self, market: MarketFeatures, news: NewsCounts) -> float: ...


@dataclass(frozen=True)
class Runtime:
    settings: Settings
    engine: Engine
    model: PredictionModel
    news: NewsClient


def get_runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]


def get_session(runtime: RuntimeDep) -> Iterator[Session]:
    with Session(runtime.engine) as session:
        yield session


DbSession = Annotated[Session, Depends(get_session)]
