"""Projects: grouping conversations, and what must survive a delete.

The important property is not CRUD — it is that **deleting a project keeps its
conversations**. A grouping is organisational metadata; losing chat history
because a folder was tidied up is irreversible and would be reported as data loss.
"""
from __future__ import annotations

import pytest
from core import chat_store


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_store, "CHATS_DB", tmp_path / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    return chat_store


def test_create_list_and_read_a_project(store):
    project = store.create_project("Alpha", "first project")
    assert project["name"] == "Alpha"
    assert project["description"] == "first project"
    assert project["memory_scope"] == f"project:{project['id']}"
    assert project["conversation_count"] == 0

    listed = store.list_projects()
    assert [item["id"] for item in listed] == [project["id"]]
    assert store.get_project(project["id"])["name"] == "Alpha"


def test_a_blank_name_is_refused(store):
    for name in ["", "   ", None]:
        with pytest.raises(ValueError, match="name is required"):
            store.create_project(name)


def test_update_rejects_an_unknown_field(store):
    project = store.create_project("Beta")
    with pytest.raises(ValueError, match="unsupported project field"):
        store.update_project(project["id"], {"colour": "red"})


def test_update_changes_only_what_was_asked_for(store):
    project = store.create_project("Gamma", "keep me")
    updated = store.update_project(project["id"], {"name": "Gamma 2"})
    assert updated["name"] == "Gamma 2"
    assert updated["description"] == "keep me"


def test_conversations_can_be_assigned_and_counted(store):
    project = store.create_project("Delta")
    first = store.create_conversation(title="one")
    second = store.create_conversation(title="two")
    store.update_conversation(first["id"], {"project_id": project["id"]})
    store.update_conversation(second["id"], {"project_id": project["id"]})

    assert store.get_project(project["id"])["conversation_count"] == 2
    assert store.get_conversation(first["id"])["project_id"] == project["id"]


def test_deleting_a_project_keeps_its_conversations(store):
    """The invariant worth a test: tidying a grouping must not delete chats."""
    project = store.create_project("Epsilon")
    conversation = store.create_conversation(title="survives")
    store.update_conversation(conversation["id"], {"project_id": project["id"]})

    assert store.delete_project(project["id"]) is True

    assert store.get_project(project["id"]) is None
    survived = store.get_conversation(conversation["id"])
    assert survived is not None, "the conversation was deleted with the project"
    assert survived["project_id"] is None, "it should be ungrouped, not removed"


def test_deleting_a_project_drops_its_memory_scope(store):
    """Notes scoped to a deleted project are unreachable, so they must go too."""
    project = store.create_project("Zeta")
    store.replace_memory(f"project:{project['id']}", ["scoped note"])
    store.delete_project(project["id"])
    assert store.get_memory(f"project:{project['id']}")["entries"] == []


def test_an_empty_project_id_ungroups(store):
    project = store.create_project("Eta")
    conversation = store.create_conversation(title="x")
    store.update_conversation(conversation["id"], {"project_id": project["id"]})
    store.update_conversation(conversation["id"], {"project_id": ""})
    assert store.get_conversation(conversation["id"])["project_id"] is None


def test_a_project_id_that_is_not_a_string_is_refused(store):
    conversation = store.create_conversation(title="x")
    with pytest.raises(ValueError, match="project_id must be a string"):
        store.update_conversation(conversation["id"], {"project_id": 42})


# ---------------------------------------------------------------------------
# Working folder: the project model's replacement for an "Agent mode" switch.
#
# A chat created inside a project inherits the project's folder as its
# `tool_root`, which is what lets the model read and write there. A chat created
# outside any project inherits nothing and keeps only the lightweight tools.
# ---------------------------------------------------------------------------


def test_a_project_carries_a_working_folder(store, tmp_path):
    store.create_project("Alpha")
    folder = tmp_path / "workspace"
    folder.mkdir()

    project = store.create_project("Beta", working_folder=str(folder))

    assert project["working_folder"] == str(folder)
    # The list route reads the same mapper; a field present on one and absent on
    # the other is how a UI shows an empty row for a project that has a folder.
    listed = {item["id"]: item for item in store.list_projects()}
    assert listed[project["id"]]["working_folder"] == str(folder)


def test_a_project_without_a_folder_reports_none(store):
    project = store.create_project("Grouping only")
    assert project["working_folder"] is None


def test_a_relative_working_folder_is_refused(store):
    with pytest.raises(ValueError, match="absolute"):
        store.create_project("Bad", working_folder="relative/dir")


def test_a_missing_working_folder_is_refused(store, tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        store.create_project("Bad", working_folder=str(tmp_path / "nope"))


def test_a_working_folder_that_is_a_file_is_refused(store, tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="directory"):
        store.create_project("Bad", working_folder=str(target))


def test_a_working_folder_can_be_cleared_and_replaced(store, tmp_path):
    first = tmp_path / "one"
    second = tmp_path / "two"
    first.mkdir()
    second.mkdir()
    project = store.create_project("Alpha", working_folder=str(first))

    updated = store.update_project(project["id"], {"working_folder": str(second)})
    assert updated["working_folder"] == str(second)

    cleared = store.update_project(project["id"], {"working_folder": None})
    assert cleared["working_folder"] is None


def test_a_chat_created_in_a_project_inherits_its_folder(store, tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    project = store.create_project("Alpha", working_folder=str(folder))

    conversation = store.create_conversation(title="inside", project_id=project["id"])

    # `tool_root` is the root the path sandbox compares against, so inheritance
    # here is the whole of "this chat may touch files".
    assert conversation["tool_root"] == str(folder)
    assert conversation["project_id"] == project["id"]


def test_a_chat_outside_a_project_gets_no_folder(store):
    conversation = store.create_conversation(title="plain")
    assert conversation["tool_root"] is None
    assert conversation["project_id"] is None


def test_a_project_without_a_folder_grants_no_file_access(store):
    project = store.create_project("Grouping only")
    conversation = store.create_conversation(title="inside", project_id=project["id"])
    # A project is a valid grouping without a folder; it must not accidentally
    # grant access to anything (there is no default directory).
    assert conversation["tool_root"] is None
    assert conversation["project_id"] == project["id"]


def test_assigning_a_chat_to_a_project_grants_its_folder(store, tmp_path):
    """Moving a chat into a project must grant the project's folder.

    Creating a chat *inside* a project inherits `working_folder` as `tool_root`,
    but assignment did not — so the only way to give an existing chat file access
    was to recreate it, and "move into project" silently left the Agent capability
    behind. Both entry points now apply the same rule.
    """
    folder = tmp_path / "work"
    folder.mkdir()
    project = store.create_project("P", working_folder=str(folder))
    chat = store.create_conversation(title="c1")
    assert chat["tool_root"] is None

    updated = store.update_conversation(chat["id"], {"project_id": project["id"]})
    assert updated["tool_root"] == str(folder)

    # Leaving the project clears the **inherited** root.
    left = store.update_conversation(chat["id"], {"project_id": None})
    assert left["tool_root"] is None


def test_leaving_a_project_keeps_a_folder_the_user_chose_itself(store, tmp_path):
    """A user-chosen folder is not the project's to revoke.

    `tool_root` has two sources — inherited from a project, or picked by the user
    for this chat. Removing the chat from the project must clear only the first;
    wiping the second would silently take away access the user granted directly.
    """
    project_folder = tmp_path / "project"
    own_folder = tmp_path / "own"
    project_folder.mkdir()
    own_folder.mkdir()
    project = store.create_project("P", working_folder=str(project_folder))
    chat = store.create_conversation(title="c1", project_id=project["id"])
    assert chat["tool_root"] == str(project_folder)

    store.update_conversation(chat["id"], {"tool_root": str(own_folder)})
    left = store.update_conversation(chat["id"], {"project_id": None})
    assert left["tool_root"] == str(own_folder)


def test_deleting_a_project_clears_only_the_inherited_folder(store, tmp_path):
    folder = tmp_path / "shared"
    other = tmp_path / "other"
    folder.mkdir()
    other.mkdir()
    project = store.create_project("P", working_folder=str(folder))
    inherited = store.create_conversation(title="inherited", project_id=project["id"])
    overridden = store.create_conversation(title="overridden", project_id=project["id"])
    store.update_conversation(overridden["id"], {"tool_root": str(other)})

    assert store.delete_project(project["id"]) is True

    assert store.get_conversation(inherited["id"])["tool_root"] is None
    assert store.get_conversation(overridden["id"])["tool_root"] == str(other)
