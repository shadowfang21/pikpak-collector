# pikpak-catalog

列出 PikPak 分享連結下的所有檔案，再用番號查資料庫，整理成 Excel。
程式與完整說明在 `.claude/skills/pikpak-catalog/`；設定在本資料夾的 `.env`。

在本資料夾用 Claude Code 可直接說「更新 PikPak 清單並整理」，或輸入 `/pikpak-catalog`。

也可以自己執行（在本資料夾）：

```powershell
python -m pip install -r .claude/skills/pikpak-catalog/scripts/requirements.txt
python .claude/skills/pikpak-catalog/scripts/pikpak_collector.py
python .claude/skills/pikpak-catalog/scripts/summarize.py
```

執行前在 `.env` 填入 `PIKPAK_TOKEN`，並把資料庫 `.sqlite` 檔放在 `PIKPAK_DB` 指定的位置。
下載處：<https://github.com/hzx123znn/r18-local-index/releases>
