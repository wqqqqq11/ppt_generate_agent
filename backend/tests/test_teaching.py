import pytest
from pydantic import ValidationError

from app.schemas.generation import LearningVisual


def test_visual_cannot_mix_retrieved_and_material_sources():
    with pytest.raises(ValidationError):
        LearningVisual(subject="cat", assetKey="retrieved-cat", imageBlockId="classroom-cat")
