from uuid import UUID

from pydantic import BaseModel

from app.domains.profiles.schemas import PhotoOut


class ProfileSummaryOut(BaseModel):
    id: UUID
    full_name: str
    age: int | None
    height_cm: int | None
    marital_status: str
    mother_tongue: str
    city: str
    state: str
    religion: str
    community: str
    highest_education: str
    occupation: str
    primary_photo: PhotoOut | None
    photos_private: bool
    is_shortlisted: bool
    interest_status: dict | None


class PublicProfileOut(ProfileSummaryOut):
    about: str
    photos: list[PhotoOut]
    education_detail: dict | None
    occupation_detail: dict | None
    family_detail: dict | None
    income_range: dict | None
