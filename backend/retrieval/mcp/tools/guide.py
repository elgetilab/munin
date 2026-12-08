"""
MCP tool: guide (skills, SMALL-CONTEXT-HARNESS 3.6).

Loads a skill's body, or one of its detail files, from the skills store
(``skills.py``). Registered only when MUNIN_SKILLS is on.
"""

from __future__ import annotations

from typing import Optional

import skills

from ..context import current_conversation_id


async def guide(name: Optional[str] = None, file: Optional[str] = None) -> dict:
    return skills.guide(name, file, conv_id=current_conversation_id.get())
