# BioWire News Desk

双击“启动BioWire新闻台.bat”启动桌面界面。

## 功能

- 多渠道 RSS 订阅，包括 GlobeNewswire、Business Wire、PR Newswire 和 Nasdaq Trader。
- 新闻搜索、来源和自选股筛选、收藏与已读管理。
- 重要性分级、事件分类与重大事件提醒。
- 自动采集，可设置间隔，并显示每轮成功、失败与新增数量。
- 新闻列表同时显示北京时间与美东时间。

## 运行环境

- Windows 和 Python 3，需安装 Tkinter。
- 安装依赖：`python -m pip install -r requirements.txt`。
- v2rayN 需保持运行，默认 SOCKS5 代理为 `127.0.0.1:10808`。
- 代理可在本地文件 `news/settings.json` 设置，该文件不提交到 Git。

## 文件

- `app.py`：Tkinter 图形界面。
- `refresh.py`：RSS 采集、识别和入库。
- `biotech.opml`：RSS 源列表。
- `news/`：本地新闻库、缓存、日志和配置，已加入 Git 忽略。

目前不使用 Windows 计划任务。启动自动采集后，程序在后台运行，关闭 GUI 时采集停止。
