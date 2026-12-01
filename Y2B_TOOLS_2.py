import json
import os
from pathlib import Path
import shutil
import sys
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)
import yt_dlp
from yt_dlp.utils import DownloadError


SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = SCRIPT_DIR / "yt_dlp_gui_config.json"

PP_LABELS = {
    "extractaudio": "Prevod audia (FFmpegExtractAudio)",
    "ffmpegmerger": "Sloucovani videa a audia (Merger)",
    "merger": "Sloucovani videa a audia (Merger)",
    "ffmpegfixupduration": "Oprava delky kontejneru",
    "ffmpegfixupmoov": "Presun moov atomu (MP4)",
    "ffmpegmetadata": "Zapis metadat a tagu",
    "metadata": "Zapis metadat a tagu",
    "movefiles": "Presun vystupniho souboru",
}


def _format_pp_name(pp_dict: dict | None) -> str:
    if not isinstance(pp_dict, dict):
        return "Post-processing"
    pp_id = str(pp_dict.get("pp") or pp_dict.get("key") or "").strip()
    if pp_id:
        return PP_LABELS.get(pp_id.lower(), pp_id)
    return "Post-processing"


def detect_default_tool(tool_stem: str) -> str:
    """Dohleda vychozi cestu k ffmpeg nebo ffprobe (vedle skriptu, v ./bin nebo v PATH)."""
    exe_name = f"{tool_stem}.exe" if os.name == "nt" else tool_stem
    candidates = [
        SCRIPT_DIR / exe_name,
        SCRIPT_DIR / "bin" / exe_name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())

    found_in_path = shutil.which(tool_stem)
    return found_in_path or ""


def load_saved_paths() -> tuple[str, str]:
    """Nacte ulozene cesty k ffmpeg a ffprobe z JSON konfigurace nebo pouzije vychozi detekci."""
    ffmpeg_default = detect_default_tool("ffmpeg")
    ffprobe_default = detect_default_tool("ffprobe")

    if not CONFIG_FILE.is_file():
        return ffmpeg_default, ffprobe_default

    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return ffmpeg_default, ffprobe_default
        saved_ffmpeg = str(data.get("ffmpeg_path") or "").strip()
        saved_ffprobe = str(data.get("ffprobe_path") or "").strip()
        return (
            saved_ffmpeg if saved_ffmpeg else ffmpeg_default,
            saved_ffprobe if saved_ffprobe else ffprobe_default,
        )
    except Exception:
        return ffmpeg_default, ffprobe_default


def save_paths_config(ffmpeg_path: str, ffprobe_path: str) -> None:
    """Ulozi cesty k obema souborum pro pristi spusteni."""
    payload = {
        "ffmpeg_path": ffmpeg_path.strip(),
        "ffprobe_path": ffprobe_path.strip(),
    }
    CONFIG_FILE.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def resolve_tool_executable(raw_path: str, tool_stem: str) -> str | None:
    """Vrati existujici cestu k spustitelnemu souboru ffmpeg/ffprobe nebo None."""
    cleaned = raw_path.strip().strip('"')
    if cleaned:
        p = Path(cleaned)
        if p.is_file():
            return str(p.resolve())
        if p.is_dir():
            exe_name = f"{tool_stem}.exe" if os.name == "nt" else tool_stem
            candidate = p / exe_name
            if candidate.is_file():
                return str(candidate.resolve())
        return None
    return shutil.which(tool_stem)


def read_urls_from_txt(txt_path: Path) -> list[str]:
    if not txt_path.exists() or not txt_path.is_file():
        raise FileNotFoundError(f"Soubor neexistuje: {txt_path}")

    urls: list[str] = []
    with txt_path.open("r", encoding="utf-8") as f:
        for line in f:
            item = line.strip()
            if item and not item.startswith("#"):
                urls.append(item)
    return urls


def format_duration(seconds: int | float | None) -> str:
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return "N/A"
    total = int(seconds)
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d} ({total} s)"
    return f"{mins:02d}:{secs:02d} ({total} s)"


def format_video_info(info: dict) -> str:
    formats = info.get("formats") or []
    ext_counts: dict[str, int] = {}
    for fmt in formats:
        ext = fmt.get("ext") or "?"
        ext_counts[ext] = ext_counts.get(ext, 0) + 1
    formats_summary = ", ".join(f"{k}: {v}" for k, v in sorted(ext_counts.items())) or "N/A"

    description = (info.get("description") or "").strip().replace("\r\n", "\n")
    if len(description) > 500:
        description = description[:497] + "..."

    lines = [
        "=== INFORMACE O VIDEU A METADATA ===",
        f"Nazev:         {info.get('title') or 'N/A'}",
        f"ID videa:      {info.get('id') or 'N/A'}",
        f"Kanal/Autor:   {info.get('uploader') or info.get('channel') or 'N/A'}",
        f"Datum nahr.:   {info.get('upload_date') or 'N/A'}",
        f"Delka:         {format_duration(info.get('duration'))}",
        f"Zhlednuti:     {info.get('view_count') if info.get('view_count') is not None else 'N/A'}",
        f"Rozliseni:     {info.get('resolution') or 'N/A'} ({info.get('fps') or '?'} fps)",
        f"Kodeky:        vcodec={info.get('vcodec') or 'N/A'}, acodec={info.get('acodec') or 'N/A'}",
        f"Dostupne fmt:  {formats_summary}",
        f"URL:           {info.get('webpage_url') or info.get('original_url') or 'N/A'}",
    ]
    if description:
        lines.extend(["Popis:", description])
    return "\n".join(lines)


class YtDlpWorker(QThread):
    log_message = Signal(str)
    replace_output = Signal(str)
    progress_update = Signal(int, str)
    finished_job = Signal(bool)

    def __init__(
        self,
        task_mode: str,
        urls: list[str],
        media_mode: str,
        out_dir: Path,
        ffmpeg_path: str = "",
        ffprobe_path: str = "",
        audio_format: str = "mp3",
        max_height: int = 1080,
    ) -> None:
        super().__init__()
        self.task_mode = task_mode
        self.urls = urls
        self.media_mode = media_mode
        self.out_dir = out_dir
        self.ffmpeg_path = ffmpeg_path.strip().strip('"')
        self.ffprobe_path = ffprobe_path.strip().strip('"')
        self.audio_format = audio_format
        self.max_height = max_height
        self._last_pct_logged = -1

    def _configure_ffmpeg_env(self, opts: dict) -> None:
        ffmpeg_resolved = resolve_tool_executable(self.ffmpeg_path, "ffmpeg")
        ffprobe_resolved = resolve_tool_executable(self.ffprobe_path, "ffprobe")

        ffmpeg_p = Path(ffmpeg_resolved) if ffmpeg_resolved else None
        ffprobe_p = Path(ffprobe_resolved) if ffprobe_resolved else None

        if ffmpeg_p and ffprobe_p and ffmpeg_p.parent == ffprobe_p.parent:
            opts["ffmpeg_location"] = str(ffmpeg_p.parent)
        elif ffmpeg_p:
            opts["ffmpeg_location"] = str(ffmpeg_p)

        if ffprobe_p:
            probe_dir = str(ffprobe_p.parent.resolve())
            current_path = os.environ.get("PATH", "")
            path_parts = current_path.split(os.pathsep) if current_path else []
            if probe_dir not in path_parts:
                os.environ["PATH"] = probe_dir + (os.pathsep + current_path if current_path else "")

    def _progress_hook(self, d: dict) -> None:
        status = d.get("status")
        if status == "downloading":
            downloaded = d.get("downloaded_bytes")
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if isinstance(downloaded, (int, float)) and isinstance(total, (int, float)) and total > 0:
                pct = (downloaded / total) * 100.0
            else:
                raw_pct = (d.get("_percent_str") or "0").strip().rstrip("%")
                try:
                    pct = float(raw_pct)
                except ValueError:
                    pct = 0.0

            pct_clamped = max(0.0, min(100.0, pct))
            speed = (d.get("_speed_str") or "N/A").strip()
            eta = (d.get("_eta_str") or "N/A").strip()
            self.progress_update.emit(int(round(pct_clamped)), f"{pct_clamped:5.1f}% | {speed} | ETA {eta}")

            bucket = int(pct_clamped // 20) * 20
            if bucket > 0 and bucket != self._last_pct_logged and bucket <= 100:
                self._last_pct_logged = bucket
                self.log_message.emit(f"    Prubeh: {bucket}% ({speed})")

        elif status == "finished":
            self._last_pct_logged = -1
            self.progress_update.emit(100, "100.0% | Stazeno, cekam na post-processing...")
            self.log_message.emit("    Stazeno, spoustim post-processing...")

    def _postprocessor_hook(self, d: dict) -> None:
        status = d.get("status")
        pp_name = _format_pp_name(d.get("postprocessor"))
        info = d.get("info_dict") if isinstance(d.get("info_dict"), dict) else {}
        filepath = info.get("filepath") or info.get("__files_to_move")

        if status == "started":
            self.progress_update.emit(100, f"PP start: {pp_name}")
            self.log_message.emit(f"    [PP start] {pp_name}")
        elif status == "finished":
            file_note = f" -> {Path(filepath).name}" if isinstance(filepath, str) and filepath else ""
            self.progress_update.emit(100, f"PP hotovo: {pp_name}")
            self.log_message.emit(f"    [PP hotovo] {pp_name}{file_note}")

    def _build_download_opts(self) -> dict:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        opts: dict = {
            "outtmpl": str(self.out_dir / "%(title)s [%(id)s].%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "ignoreerrors": False,
            "progress_hooks": [self._progress_hook],
            "postprocessor_hooks": [self._postprocessor_hook],
        }
        self._configure_ffmpeg_env(opts)

        if self.media_mode == "audio":
            opts.update({
                "format": "bestaudio/best",
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": self.audio_format,
                        "preferredquality": "0",
                    }
                ],
            })
        else:
            opts.update({
                "format": f"bv*[height<={self.max_height}]+ba/b[height<={self.max_height}]/best",
                "merge_output_format": "mp4",
            })
        return opts

    def run(self) -> None:
        if self.task_mode == "metadata":
            self._run_metadata()
        else:
            self._run_download()

    def _run_metadata(self) -> None:
        blocks: list[str] = []
        ydl_opts = {"quiet": True, "no_warnings": True, "noplaylist": True}
        total = len(self.urls)

        for idx, url in enumerate(self.urls, start=1):
            pct = int(((idx - 1) / max(1, total)) * 100)
            self.progress_update.emit(pct, f"Nacitam metadata {idx}/{total}...")
            self.log_message.emit(f"[{idx}/{total}] {url}")
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    if isinstance(info, dict):
                        blocks.append(f"[{idx}/{total}]\n{format_video_info(info)}")
                    else:
                        blocks.append(f"[{idx}/{total}] {url} -> Zadna metadata")
            except DownloadError as exc:
                blocks.append(f"[{idx}/{total}] {url}\nCHYBA yt-dlp: {exc}")
            except Exception as exc:
                blocks.append(f"[{idx}/{total}] {url}\nCHYBA: {exc}")

        self.progress_update.emit(100, "100.0% | Metadata nactena")
        self.replace_output.emit("\n\n".join(blocks) if blocks else "Zadny vysledek.")
        self.finished_job.emit(True)

    def _run_download(self) -> None:
        opts = self._build_download_opts()
        ok_count = 0
        err_count = 0
        total = len(self.urls)

        for idx, url in enumerate(self.urls, start=1):
            self._last_pct_logged = -1
            self.progress_update.emit(0, f"Polozka {idx}/{total} | Pripravuji...")
            self.log_message.emit(f"[{idx}/{total}] {url}")
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    title = (info or {}).get("title") or url
                    self.log_message.emit(f"  Stahuji: {title}")
                    ydl.download([url])
                    ok_count += 1
                    self.log_message.emit(f"  Hotovo: {title}")
            except DownloadError as exc:
                err_count += 1
                self.log_message.emit(f"  CHYBA yt-dlp: {exc}")
            except Exception as exc:
                err_count += 1
                self.log_message.emit(f"  CHYBA: {exc}")

        self.progress_update.emit(100, f"Dokonceno ({ok_count} OK / {err_count} chyb)")
        self.log_message.emit(f"Souhrn: uspesne {ok_count}, chyby {err_count}.")
        self.finished_job.emit(err_count == 0)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("YoutubeDownloader & Info | written by: alien.d")
        self.resize(840, 680)
        self._worker: YtDlpWorker | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        saved_ffmpeg, saved_ffprobe = load_saved_paths()

        mode_group = QGroupBox("Rezim vystupu")
        mode_layout = QHBoxLayout(mode_group)
        self.radio_audio = QRadioButton("Audio")
        self.radio_audio.setChecked(True)
        self.radio_video = QRadioButton("Video (MP4)")
        self.combo_audio_fmt = QComboBox()
        self.combo_audio_fmt.addItems(["mp3", "m4a", "opus", "wav", "flac"])
        self.combo_max_res = QComboBox()
        self.combo_max_res.addItems(["720", "1080", "1440", "2160"])
        self.combo_max_res.setCurrentText("1080")

        mode_layout.addWidget(self.radio_audio)
        mode_layout.addWidget(QLabel("Format audia:"))
        mode_layout.addWidget(self.combo_audio_fmt)
        mode_layout.addSpacing(16)
        mode_layout.addWidget(self.radio_video)
        mode_layout.addWidget(QLabel("Max vyska (px):"))
        mode_layout.addWidget(self.combo_max_res)
        mode_layout.addStretch()
        root.addWidget(mode_group)

        src_group = QGroupBox("Zdroj URL a vystup")
        form = QFormLayout(src_group)

        self.radio_single_url = QRadioButton("Jedna URL adresa")
        self.radio_single_url.setChecked(True)
        self.radio_txt_file = QRadioButton("Soubor .txt s URL")
        src_radio_row = QHBoxLayout()
        src_radio_row.addWidget(self.radio_single_url)
        src_radio_row.addWidget(self.radio_txt_file)
        src_radio_row.addStretch()
        form.addRow("Zdroj:", src_radio_row)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://www.youtube.com/watch?v=...")
        form.addRow("URL adresa:", self.url_edit)

        txt_row = QHBoxLayout()
        self.txt_edit = QLineEdit("urls.txt")
        self.btn_browse_txt = QPushButton("Vybrat .txt...")
        self.btn_browse_txt.clicked.connect(self._browse_txt)
        txt_row.addWidget(self.txt_edit)
        txt_row.addWidget(self.btn_browse_txt)
        form.addRow("Soubor .txt:", txt_row)

        dir_row = QHBoxLayout()
        self.out_dir_edit = QLineEdit("./downloads")
        self.btn_browse_dir = QPushButton("Vybrat slozku...")
        self.btn_browse_dir.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.out_dir_edit)
        dir_row.addWidget(self.btn_browse_dir)
        form.addRow("Vystupni slozka:", dir_row)

        root.addWidget(src_group)

        tools_group = QGroupBox("Nastroje FFmpeg (ulozene mezi spustenimi)")
        tools_form = QFormLayout(tools_group)

        ffmpeg_row = QHBoxLayout()
        self.ffmpeg_edit = QLineEdit(saved_ffmpeg)
        self.ffmpeg_edit.setPlaceholderText("Cesta k ffmpeg.exe")
        self.btn_browse_ffmpeg = QPushButton("Vybrat ffmpeg...")
        self.btn_browse_ffmpeg.clicked.connect(self._browse_ffmpeg)
        ffmpeg_row.addWidget(self.ffmpeg_edit)
        ffmpeg_row.addWidget(self.btn_browse_ffmpeg)
        tools_form.addRow("ffmpeg.exe:", ffmpeg_row)

        ffprobe_row = QHBoxLayout()
        self.ffprobe_edit = QLineEdit(saved_ffprobe)
        self.ffprobe_edit.setPlaceholderText("Cesta k ffprobe.exe")
        self.btn_browse_ffprobe = QPushButton("Vybrat ffprobe...")
        self.btn_browse_ffprobe.clicked.connect(self._browse_ffprobe)
        ffprobe_row.addWidget(self.ffprobe_edit)
        ffprobe_row.addWidget(self.btn_browse_ffprobe)
        tools_form.addRow("ffprobe.exe:", ffprobe_row)

        root.addWidget(tools_group)

        btn_row = QHBoxLayout()
        self.btn_info = QPushButton("Zobrazit metadata")
        self.btn_info.clicked.connect(self._start_metadata)
        self.btn_download = QPushButton("Stahnout")
        self.btn_download.clicked.connect(self._start_download)
        self.btn_clear = QPushButton("Vycistit vystup")
        self.btn_clear.clicked.connect(self._clear_output)

        btn_row.addWidget(self.btn_info)
        btn_row.addWidget(self.btn_download)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_clear)
        root.addLayout(btn_row)

        prog_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_label = QLabel("Pripraveno")
        prog_row.addWidget(self.progress_bar, stretch=2)
        prog_row.addWidget(self.progress_label, stretch=3)
        root.addLayout(prog_row)

        self.output_box = QPlainTextEdit()
        self.output_box.setReadOnly(True)
        self.output_box.setPlainText("Zadejte URL nebo vyberte .txt soubor a zvolte akci.")
        root.addWidget(self.output_box, stretch=1)

    def _persist_tool_paths(self) -> tuple[str, str]:
        ffmpeg_val = self.ffmpeg_edit.text().strip().strip('"')
        ffprobe_val = self.ffprobe_edit.text().strip().strip('"')
        save_paths_config(ffmpeg_val, ffprobe_val)
        return ffmpeg_val, ffprobe_val

    def _browse_txt(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Vybrat soubor se seznamem URL",
            str(Path.cwd()),
            "Textove soubory (*.txt);;Vsechny soubory (*.*)",
        )
        if path:
            self.txt_edit.setText(path)
            self.radio_txt_file.setChecked(True)

    def _browse_dir(self) -> None:
        current = self.out_dir_edit.text().strip() or str(Path.cwd())
        folder = QFileDialog.getExistingDirectory(self, "Vybrat vystupni slozku", current)
        if folder:
            self.out_dir_edit.setText(folder)

    def _browse_tool(self, target_edit: QLineEdit, title: str, exe_pattern: str) -> None:
        raw = target_edit.text().strip().strip('"')
        start_dir = str(Path(raw).parent) if raw else str(SCRIPT_DIR)
        file_filter = (
            f"Spustitelne soubory ({exe_pattern});;Vsechny soubory (*.*)"
            if os.name == "nt"
            else "Vsechny soubory (*.*)"
        )
        path, _ = QFileDialog.getOpenFileName(self, title, start_dir, file_filter)
        if path:
            target_edit.setText(path)
            self._persist_tool_paths()

    def _browse_ffmpeg(self) -> None:
        self._browse_tool(self.ffmpeg_edit, "Vybrat ffmpeg.exe", "ffmpeg*.exe")

    def _browse_ffprobe(self) -> None:
        self._browse_tool(self.ffprobe_edit, "Vybrat ffprobe.exe", "ffprobe*.exe")

    def _clear_output(self) -> None:
        self.output_box.clear()
        self.progress_bar.setValue(0)
        self.progress_label.setText("Pripraveno")

    def _collect_urls(self) -> list[str]:
        if self.radio_txt_file.isChecked():
            txt_raw = self.txt_edit.text().strip().strip('"')
            return read_urls_from_txt(Path(txt_raw))
        single = self.url_edit.text().strip().strip('"')
        return [single] if single else []

    def _set_controls_enabled(self, enabled: bool) -> None:
        self.btn_info.setEnabled(enabled)
        self.btn_download.setEnabled(enabled)
        self.btn_browse_txt.setEnabled(enabled)
        self.btn_browse_dir.setEnabled(enabled)
        self.btn_browse_ffmpeg.setEnabled(enabled)
        self.btn_browse_ffprobe.setEnabled(enabled)

    def _on_log_message(self, line: str) -> None:
        self.output_box.appendPlainText(line)

    def _on_replace_output(self, text: str) -> None:
        self.output_box.setPlainText(text)

    def _on_progress_update(self, value: int, status_text: str) -> None:
        self.progress_bar.setValue(max(0, min(100, value)))
        self.progress_label.setText(status_text)

    def _on_worker_finished(self, _ok: bool) -> None:
        self._set_controls_enabled(True)
        self._worker = None

    def _start_job(self, task_mode: str) -> None:
        if self._worker is not None and self._worker.isRunning():
            return

        try:
            urls = self._collect_urls()
            if not urls:
                QMessageBox.warning(self, "Chyba vstupu", "Zadejte platnou URL adresu nebo neprazdny .txt soubor.")
                return
        except Exception as exc:
            QMessageBox.critical(self, "Chyba vstupu", str(exc))
            return

        ffmpeg_path, ffprobe_path = self._persist_tool_paths()

        if task_mode == "download":
            missing: list[str] = []
            if not resolve_tool_executable(ffmpeg_path, "ffmpeg"):
                missing.append("ffmpeg")
            if not resolve_tool_executable(ffprobe_path, "ffprobe"):
                missing.append("ffprobe")
            if missing:
                QMessageBox.warning(
                    self,
                    "Chybi FFmpeg / FFprobe",
                    "Nepodarilo se dohledat: " + ", ".join(missing) + ".\n"
                    "Nastavte cesty v sekci Nastroje FFmpeg nebo je pridejte do PATH.",
                )
                return

        media_mode = "audio" if self.radio_audio.isChecked() else "video"
        audio_format = self.combo_audio_fmt.currentText()
        max_height = int(self.combo_max_res.currentText())
        out_dir = Path((self.out_dir_edit.text() or "./downloads").strip().strip('"'))

        self._set_controls_enabled(False)
        self.progress_bar.setValue(0)
        self.progress_label.setText("Spoustim...")

        if task_mode == "metadata":
            self.output_box.setPlainText(f"Nacitam metadata pro {len(urls)} polozek...\n")
        else:
            rezim_popis = f"Audio ({audio_format.upper()})" if media_mode == "audio" else f"Video (MP4 max {max_height}p)"
            self.output_box.setPlainText(f"Spoustim stahovani ({len(urls)} polozek, {rezim_popis}) do '{out_dir}'...\n")

        self._worker = YtDlpWorker(
            task_mode=task_mode,
            urls=urls,
            media_mode=media_mode,
            out_dir=out_dir,
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            audio_format=audio_format,
            max_height=max_height,
        )
        self._worker.log_message.connect(self._on_log_message)
        self._worker.replace_output.connect(self._on_replace_output)
        self._worker.progress_update.connect(self._on_progress_update)
        self._worker.finished_job.connect(self._on_worker_finished)
        self._worker.start()

    def _start_metadata(self) -> None:
        self._start_job("metadata")

    def _start_download(self) -> None:
        self._start_job("download")

    def closeEvent(self, event) -> None:
        self._persist_tool_paths()
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())