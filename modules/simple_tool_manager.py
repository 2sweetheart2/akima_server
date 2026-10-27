import datetime
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import tool

from utils.idk import ZN


@dataclass
class ToolResult:
    result: bool = True
    data: Any = None


@tool
def agent_tool_get_note_in_sql(note_key: str):
    """Call this function to get note in SQL database by giving note_key"""
    try:
        # r = sql_req('SELECT note_data FROM notes WHERE note_key=%s', note_key, fetch_one=True)
        # return ToolResult(data=r)
        return ToolResult()
    except Exception as e:
        return ToolResult(False, str(e))


@tool
def agent_tool_update_or_add_note_in_sql(note_key: str, note_data: str):
    """Call this function to create or update note in SQL database by giving note_key"""
    try:
        # r = sql_req('SELECT note_data FROM notes WHERE note_key=%s', note_key, fetch_one=True)
        # if r is None:
            # sql_req('INSERT INTO note_data (note_key, note_data) VALUES( %s,%s)', note_key, note_data)
        # else:
        #     sql_req('UPDATE notes SET note_data=%s WHERE note_key=%s', note_data, note_key)
        return ToolResult()
    except Exception as e:
        return ToolResult(False, str(e))


@tool
def agent_tool_delete_note_in_sql(note_key: str):
    """Call this function to delete note in SQL database by giving note_key"""
    try:
        # sql_req('DELETE FROM notes WHERE note_key=%s', note_key)
        return ToolResult()
    except Exception as e:
        return ToolResult(False, str(e))


@tool
def agent_tool_get_notes_in_sql():
    """Call this function to get all note in SQL database"""
    try:
        # r = sql_req('SELECT * FROM notes', fetch_all=True)
        # return ToolResult(data=r)
        return ToolResult()
    except Exception as e:
        return ToolResult(False, str(e))


@tool
def agent_tool_get_datetime() -> datetime:
    """Get current datetime"""
    return datetime.datetime.now(ZN)

@tool
def get_current_geolocation() -> str:
    """Get current geolocation"""
    return f'Russian Federation, St. Petersburg.'


def get_tools():
    return [agent_tool_get_datetime]
