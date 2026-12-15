from typing import Annotated

from pydantic import Field

PositiveInteger32 = Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]
