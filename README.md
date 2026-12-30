# pikpak-catalog

列出 PikPak 分享連結下的所有檔案，再用番號查資料庫，整理成 Excel。
程式與完整說明在 `.claude/skills/pikpak-catalog/`；設定在本資料夾的 `.env`。

在本資料夾用 Claude Code 可直接說「更新 PikPak 清單並整理」，或輸入 `/pikpak-catalog`。

也可以自己執行（在本資料夾）：

```powershell
python -m pip install -r .claude/skills/pikpak-catalog/scripts/requirements.txt
python .claude/skills/pikpak-catalog/scripts/pikpak_collector.py
python .claude/skills/pikpak-catalog/scripts/update_database.py
python .claude/skills/pikpak-catalog/scripts/summarize.py
```

執行前在 `.env` 填入 `PIKPAK_TOKEN` 和 `PIKPAK_DB=r18.sqlite`。
`update_database.py` 從 [R18.dev](https://r18.dev/dumps) 的官方資料建立番號資料庫（每週二更新）；已是最新時不會重新下載。
