from pydantic import BaseModel, Field


class Fact(BaseModel):
    value: str | int | float | bool | None = None
    confidence: float = Field(default=0, ge=0, le=1)
    source: str = "нет данных"


class Listing(BaseModel):
    rental_term: Fact = Field(default_factory=Fact)
    address_raw: Fact = Field(default_factory=Fact)
    walk_claimed_min: Fact = Field(default_factory=Fact)
    walk_manual: Fact = Field(default_factory=Fact)
    base_price: Fact = Field(default_factory=Fact)
    price_from: Fact = Field(default_factory=Fact)
    utilities: Fact = Field(default_factory=Fact)
    format: Fact = Field(default_factory=Fact)
    rooms: Fact = Field(default_factory=Fact)
    bedrooms: Fact = Field(default_factory=Fact)
    area: Fact = Field(default_factory=Fact)
    floor: Fact = Field(default_factory=Fact)
    floors: Fact = Field(default_factory=Fact)
    last_floor: Fact = Field(default_factory=Fact)
    metro: Fact = Field(default_factory=Fact)
    walk_claimed: Fact = Field(default_factory=Fact)
    walk_calculated: Fact = Field(default_factory=Fact)
    contact_type: Fact = Field(default_factory=Fact)
    pets: Fact = Field(default_factory=Fact)
    children: Fact = Field(default_factory=Fact)
