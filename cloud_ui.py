# -*- coding: utf-8 -*-
"""Streamlit 运行时占位页面。

云端对外页面由根路由直接托管 web/index.html（原版前端），
本文件仅作为 st.App 运行时要求的脚本入口，正常访问不会进入此页面。
"""
import streamlit as st

st.set_page_config(page_title="聊大灵策 · 校园活动策划工作台", layout="wide")
st.write("聊大灵策 · 校园活动策划工作台")
