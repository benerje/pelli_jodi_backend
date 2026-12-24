from dataclasses import dataclass

from fastapi import Query


@dataclass
class Page:
    page: int = 1
    page_size: int = 20

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def page_params(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50)) -> Page:
    return Page(page=page, page_size=page_size)
