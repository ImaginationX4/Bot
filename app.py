import os
from pathlib import Path

import streamlit as st

from room import Room

st.set_page_config(page_title="Group chat", page_icon="💬")


@st.cache_resource
def open_room():
    return Room(Path(__file__).resolve().parent / "group-data")


def submit(action, value):
    try:
        action(value)
    except ValueError as error:
        st.error(str(error))
    else:
        st.rerun()


room = open_room()
people, _, _, _ = room.snapshot()
if not people:
    st.title("Create your group")
    size = st.number_input("Group size", min_value=2, max_value=5, value=2)
    members = []
    for index in range(size):
        name_col, role_col = st.columns(2)
        label = "Name (group owner)" if index == 0 else "Name"
        default = ("Mei", "Bo")[index] if index < 2 else ""
        name = name_col.text_input(label, default, key=f"name_{index}", max_chars=60)
        role = role_col.text_input("Role", key=f"role_{index}")
        members.append((name, role))
    if st.button("Create group", type="primary"):
        submit(room.create, members)
    st.stop()

with st.sidebar:
    st.header("Group members")
    for index, (name, role) in enumerate(people):
        st.subheader(name)
        if index == 0:
            st.caption("Group owner · default speaker")
        st.text(role)
    if st.button("Open work folder"):
        os.startfile(room.work)
    st.header("任务白板（Tasks）")
    board = st.empty()

st.title("Group chat")


@st.fragment(run_every=1)
def chat():
    _, messages, active, tasks = room.snapshot()
    with board.container():
        if not tasks:
            st.caption("暂无任务")
        for task in tasks:
            st.text(f"#{task['id']} · {task['assignee']} · {task['status']}")
            st.write(task["goal"])
            if task["status"] in ("DONE", "FAILED"):
                with st.expander(f"结果 · #{task['id']}"):
                    st.text(task["result"])
    for name, kind, body in messages:
        if kind == "Tool":
            title, _, detail = body.partition("\n")
            with st.expander(f"{name} · {title}"):
                st.code(detail or title, language=None)
        else:
            with st.chat_message("user" if kind in ("Chat", "Task") else name):
                st.caption(f"{name} · {kind}")
                if kind == "Stopped":
                    st.error(body)
                else:
                    st.markdown(body)
    if active:
        st.status(active, state="running")
    message = st.chat_input("Message the group, or @mention a member", disabled=bool(active))
    if message:
        submit(room.start, message)


chat()
