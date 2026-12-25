from datetime import date
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator


class LocationIn(BaseModel):
    country: str = 'India'
    state: str = ''
    city: str = ''


class LocationOut(LocationIn):
    pass


class ReligionIn(BaseModel):
    religion: str = ''
    community: str = ''
    sub_community: str = ''
    gothram: str = ''
    raasi: str = ''
    star: str = ''
    manglik_status: str = ''


class ReligionOut(ReligionIn):
    pass


class EducationIn(BaseModel):
    highest_education: str = ''
    field_of_study: str = ''
    institution: str = ''


class EducationOut(EducationIn):
    pass


class CareerIn(BaseModel):
    occupation: str = ''
    employer: str = ''
    employment_type: str = ''
    annual_income_min: int | None = Field(default=None, ge=0)
    annual_income_max: int | None = Field(default=None, ge=0)
    currency: str = 'INR'

    @model_validator(mode='after')
    def valid_income(self):
        if (
            self.annual_income_min is not None
            and self.annual_income_max is not None
            and self.annual_income_min > self.annual_income_max
        ):
            raise ValueError('annual_income_min cannot exceed annual_income_max.')
        return self


class CareerOut(CareerIn):
    pass


class FamilyIn(BaseModel):
    family_type: str = ''
    family_status: str = ''
    father_occupation: str = ''
    mother_occupation: str = ''
    brothers: int = Field(default=0, ge=0)
    sisters: int = Field(default=0, ge=0)


class FamilyOut(FamilyIn):
    pass


class LifestyleIn(BaseModel):
    diet: str = Field(default='', pattern='^(|vegetarian|non_vegetarian|eggetarian|vegan)$')
    smoking: str = Field(default='', pattern='^(|never|occasionally|regularly)$')
    drinking: str = Field(default='', pattern='^(|never|occasionally|regularly)$')
    exercise: str = Field(default='', pattern='^(|daily|often|sometimes|rarely)$')


class LifestyleOut(LifestyleIn):
    pass


class PreferenceIn(BaseModel):
    min_age: int = Field(default=21, ge=18, le=80)
    max_age: int = Field(default=40, ge=18, le=80)
    min_height_cm: int | None = Field(default=None, ge=100, le=250)
    max_height_cm: int | None = Field(default=None, ge=100, le=250)
    min_income: int | None = Field(default=None, ge=0)
    max_income: int | None = Field(default=None, ge=0)
    religions: Annotated[list[Annotated[str, StringConstraints(max_length=64)]], Field(max_length=20)] = []
    communities: Annotated[list[Annotated[str, StringConstraints(max_length=80)]], Field(max_length=20)] = []
    mother_tongues: Annotated[list[Annotated[str, StringConstraints(max_length=64)]], Field(max_length=20)] = []
    educations: Annotated[list[Annotated[str, StringConstraints(max_length=96)]], Field(max_length=20)] = []
    occupations: Annotated[list[Annotated[str, StringConstraints(max_length=96)]], Field(max_length=20)] = []
    marital_statuses: Annotated[list[Annotated[str, StringConstraints(max_length=24)]], Field(max_length=20)] = []
    states: Annotated[list[Annotated[str, StringConstraints(max_length=80)]], Field(max_length=20)] = []
    cities: Annotated[list[Annotated[str, StringConstraints(max_length=80)]], Field(max_length=20)] = []

    @model_validator(mode='after')
    def valid_ranges(self):
        if self.min_age > self.max_age:
            raise ValueError('min_age cannot exceed max_age.')
        if (
            self.min_height_cm is not None
            and self.max_height_cm is not None
            and self.min_height_cm > self.max_height_cm
        ):
            raise ValueError('min_height_cm cannot exceed max_height_cm.')
        if self.min_income is not None and self.max_income is not None and self.min_income > self.max_income:
            raise ValueError('min_income cannot exceed max_income.')
        return self


class PreferenceOut(PreferenceIn):
    pass


class PhotoOut(BaseModel):
    id: UUID
    url: str
    thumbnail_url: str
    is_primary: bool
    is_private: bool
    moderation_status: str


class ProfileWrite(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    profile_for: str | None = Field(default=None, pattern='^(self|son|daughter|sibling|relative)$')
    gender: str | None = Field(default=None, pattern='^(male|female)$')
    date_of_birth: date | None = None
    height_cm: int | None = Field(default=None, ge=100, le=250)
    marital_status: str | None = Field(default=None, pattern='^(never_married|divorced|widowed|awaiting_divorce)$')
    mother_tongue: str | None = Field(default=None, max_length=64)
    about: str | None = Field(default=None, max_length=2000)
    visibility: str | None = Field(default=None, pattern='^(public|hidden)$')
    photos_private: bool | None = None
    show_income: bool | None = None
    location: LocationIn | None = None
    religion: ReligionIn | None = None
    education: EducationIn | None = None
    occupation: CareerIn | None = None
    family: FamilyIn | None = None
    lifestyle: LifestyleIn | None = None
    preferences: PreferenceIn | None = None

    @field_validator('date_of_birth', mode='before')
    @classmethod
    def empty_birth_date(cls, value):
        return None if value in ('', None) else value

    @field_validator('date_of_birth')
    @classmethod
    def adult(cls, value: date | None) -> date | None:
        if value is None:
            return value
        today = date.today()
        age = today.year - value.year - ((today.month, today.day) < (value.month, value.day))
        if age < 18 or age > 100:
            raise ValueError('Profile age must be between 18 and 100 years.')
        return value


class ProfileOut(BaseModel):
    id: UUID
    status: str
    completion_percentage: int
    full_name: str
    profile_for: str
    gender: str
    date_of_birth: date | None
    age: int | None
    height_cm: int | None
    marital_status: str
    mother_tongue: str
    about: str
    visibility: str
    photos_private: bool
    show_income: bool
    location: LocationOut | None
    religion: ReligionOut | None
    education: EducationOut | None
    occupation: CareerOut | None
    family: FamilyOut | None
    lifestyle: LifestyleOut | None
    preferences: PreferenceOut | None
    verification_status: str
    verified: bool
    photos: list[PhotoOut]
    created_at: str
    updated_at: str


class OnboardingStatusOut(BaseModel):
    status: str
    completion_percentage: int
    missing_sections: list[str]
    next_step: str | None
    can_resume: bool
