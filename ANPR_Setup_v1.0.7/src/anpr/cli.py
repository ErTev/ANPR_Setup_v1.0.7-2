"""Typer CLI entry point — `anpr ...`."""

# Komut satırından sunucu, test ve yardımcı ANPR işlemlerini başlatır.
# Komut eşlemesi:
#   anpr version        -> version()
#   anpr infer <image>  -> infer(...)
#   anpr serve          -> serve(...)
#   anpr dump-config    -> dump_config()
from __future__ import annotations

import json
import os
import secrets
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from anpr import __version__
from anpr.config import get_settings
from anpr.logging import configure_logging, get_logger

app = typer.Typer(
    name="anpr",
    help="Automatic Number Plate Recognition CLI.",
    no_args_is_help=True,
    add_completion=False,
)

console = Console()
log = get_logger(__name__)


@app.callback()#tüm komutlar için ön ayar fonksiyonu
def _root(
    log_level: Annotated[str, typer.Option("--log-level", envvar="ANPR_LOG_LEVEL")] = "INFO",#logların ne kadar ayrıntılı olacagına gore sıralar
    log_json: Annotated[bool, typer.Option("--log-json", envvar="ANPR_LOG_JSON")] = False,
) -> None:#deger donmesın none yap 
    configure_logging(level=log_level, json=log_json)#log sıstemını kurar 


@app.command()
def version() -> None:
    """Print the package version."""
    console.print(f"anpr {__version__}")


@app.command("dump-config")# mevcut ayarları gösterir, gizli degerlerı maskeler, cıktıyı json formatında verır
def dump_config() -> None:
    """Print the effective settings (secrets redacted)."""
    settings = get_settings()#confıg.py ıcındekı ayarları alır 
    data = settings.model_dump()#ayarları sozluk(okunabılır) hale getırır
    if "plate_hmac_pepper" in data:#ayarlar ıcınde gızlı bılgı var mı dıye kontrol eder
        data["plate_hmac_pepper"] = "***"#varsa yerıne yıldız koyar kamera sıfresı gıbı
    console.print_json(json.dumps(data, default=str))


@app.command("generate-pepper")
def generate_pepper() -> None:
    """Generate a fresh HMAC pepper for ANPR_PLATE_HMAC_PEPPER."""
    console.print(secrets.token_hex(32))#32 bıtlık rastgele güvenli bir deger uretır 
#hashlemek yetmez paper eklendı(gızlı bır tuz)

@app.command()
# bu fonk. tek bır resım uzerınden plaka tespıtı yapar test ıcın eklendıı
def infer(
    image: Annotated[Path, typer.Argument(help="Path to image file.")],
    json_out: Annotated[bool, typer.Option("--json", help="Emit JSON instead of a table.")] = False,
) -> None:
    """Detect plates and OCR them in a single image."""
    if not image.exists():#gorselın yolu gelmemeısse calıssın 
        console.print(f"[red]File not found:[/red] {image}")
        raise typer.Exit(code=2)

    from anpr.detector.fast_alpr import FastAlprDetector #plaka tespıtı ıcın model
    from anpr.detector_catalog import detector_model_path, selected_detector_model_id
    from anpr.ocr.fast_plate import FastPlateOcr# ocr ıcın model
    from anpr.pipeline import infer_image#gorsel uzerınden gercek zamanlı tespıt fonksıyonu 

    settings = get_settings()#proje ayarlarını alır 
    detector_model_id = selected_detector_model_id(settings.app_root)
    detector = FastAlprDetector(#plaka tespıt modelını olusturur
        model_name=detector_model_id,# hangi modeli kullancagını belirtilir
        conf_threshold=settings.detector_conf_threshold,#guven esıgını belırler
        model_path=detector_model_path(settings.app_root, detector_model_id),
    )
    reader = FastPlateOcr(model_name=settings.ocr_model, device=settings.device)# kullanıalacak ocr modelını baslatıyoruz

    log.info("inference.start", image=str(image))#plaka tanıma ıslemı basladıgında infer komutu basladı seklınde log kaydı yazar 
    reads = infer_image(image, detector, reader)#fonksiyona resim,model ve ocr modelini verir
    #once plaka tespıtı yapar daha sorna her bolgeyı ocr uzerınden gecırır en son tespıt sonuclarını reads ıcıne koyar
    log.info("inference.done", count=len(reads))#ıslem bıttıgınde kac plaka bulduysa loglar

    if json_out:
        #inferden donen deger json==true ıse sonucları json formatına cevirip ekrana yazdırır verılmezse tablo formatında gosterır
        out = [
            {
                "bbox": r.detection.bbox.as_xyxy(),
                "detection_confidence": r.detection.confidence,
                "raw_text": r.raw_text,
                "normalized_text": r.normalized_text,
                "parsed": (
                    {
                        "province_code": r.parsed.province_code,
                        "province_name": r.parsed.province_name,
                        "letters": r.parsed.letters,
                        "digits": r.parsed.digits,
                        "canonical": r.parsed.canonical,
                    }
                    if r.parsed
                    else None
                ),
            }
            for r in reads
        ]
        console.print_json(json.dumps(out, ensure_ascii=False))
        return

    if not reads:# plaka bulunamadıysa plaka bulunamadı yazacak unutma arayuzde turkce olmalı
        console.print("[yellow]No plates detected.[/yellow]")
        return

    table = Table(title=f"Detections in {image.name}")# tablo olusuturulur her tespıt ıcın bır satır eklenır
    table.add_column("BBox", style="cyan")
    table.add_column("Det conf")#gucen oranı
    table.add_column("Raw OCR")#ocr sonucu
    table.add_column("Plate")
    table.add_column("Province")
    for r in reads:
        bb = r.detection.bbox
        table.add_row(
            f"({bb.x1},{bb.y1})-({bb.x2},{bb.y2})",
            f"{r.detection.confidence:.2f}",
            r.raw_text or "—",
            r.parsed.canonical if r.parsed else "[red](invalid)[/red]",
            r.parsed.province_name if r.parsed else "—",
        )
    console.print(table)#yukarıda olusturulan tabloyu ekrana basar


@app.command()# fonksiyonun bir CLI komutu oldugunu belirtir
def serve(# host hangı ıp nın dınlenecegını 
    host: Annotated[str, typer.Option(envvar="ANPR_API_HOST")] = "0.0.0.0",# sunucunun hangı adreste calısacagını belırtır 
    port: Annotated[int, typer.Option(envvar="ANPR_API_PORT")] = 8000,# hangı protu kullnacak
    reload: Annotated[bool, typer.Option("--reload", help="Auto-reload on file changes.")] = False,#kod degısınce otomatık yenıden baslatsın dıye eklendı
    ) -> None:
    """Start the FastAPI inference server."""
    import uvicorn

    uvicorn.run(#FastAPI uygulamasını çalısan bır web sunucusu olarak baslatır 
        "anpr.api.app:create_app",# app.py içindeki create_app fonkısyonunu cagırır bu tum arka plan baslangıc ıslerını kurar 
        factory=True,
        host=host,
        port=port,
        reload=reload,
    )


# komut satırı işlemleri içindeki bu yardımcı adımı yürütür.
def _is_loopback_bind_host(host: str) -> bool:# verılen host adresın yerel agmı bakar
    # Pencere-bağımlı backend dış ağdan erişilemesin diye yalnızca loopback kabul edilir.
    if host.lower() == "localhost":#ag yerelse true doner 
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


# komut satırı işlemleri içindeki bu yardımcı adımı yürütür.
def _write_runtime_pid(path: Path, launch_id: str) -> None:
    # Başlatıcının yarım yazılmış PID dosyası görmemesi için geçici dosyayı atomik değiştirir.
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    temporary_path.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "launch_id": launch_id,
                "version": __version__,
            },
            separators=(",", ":"),
        ),
        encoding="ascii",
    )
    os.replace(temporary_path, path)


# komut satırı işlemleri içindeki bu yardımcı adımı yürütür.
def _remove_runtime_pid(path: Path) -> None:
    # Yalnızca bu backend'in yazdığı PID kaydını temizler; başka sürecin kaydına dokunmaz.
    try:
        state = json.loads(path.read_text(encoding="ascii"))
        if int(state.get("pid", -1)) == os.getpid():
            path.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        pass


@app.command("window-server", hidden=True)
# komut satırı işlemleri için bu işlemi yürütür.
def window_server(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option(min=1, max=65535)] = 8000,
    pid_file: Annotated[Path, typer.Option("--pid-file")] = Path("data/backend.pid"),
) -> None:
    """Run the local server until the final dashboard window closes."""
    if not _is_loopback_bind_host(host):
        console.print("[red]Window server must bind to a loopback address.[/red]")
        raise typer.Exit(code=2)

    from anpr.api.app import create_app
    from anpr.api.window_lifecycle import (
        WINDOW_LAUNCH_ID_ENV,
        WINDOW_TOKEN_ENV,
        clear_window_lifecycle,
        configure_window_lifecycle,
    )

    token = os.environ.pop(WINDOW_TOKEN_ENV, "").strip()
    launch_id = os.environ.pop(WINDOW_LAUNCH_ID_ENV, "").strip()
    # Gizli değerler okunur okunmaz ortam değişkenlerinden silinir; alt süreçlere taşınmaz.
    if len(token) != 64:
        console.print("[red]Secure window lifecycle token is missing.[/red]")
        raise typer.Exit(code=2)

    import uvicorn

    application = create_app()
    config = uvicorn.Config(
        application,
        host=host,
        port=port,
        timeout_graceful_shutdown=45,
        ws_ping_interval=10.0,
        ws_ping_timeout=10.0,
    )
    server = uvicorn.Server(config)
    manager = configure_window_lifecycle(
        token,
        launch_id,
        lambda: setattr(server, "should_exit", True),
    )

    pid_file = pid_file.resolve()
    # Sağlık kontrolü ve güvenli yeniden başlatma için backend kimliğini diske yazar.
    _write_runtime_pid(pid_file, manager.launch_id)
    try:
        server.run()
    finally:
        _remove_runtime_pid(pid_file)
        clear_window_lifecycle(manager)


# komut satırı işlemleri için bu işlemi yürütür.
def main() -> None:
    app()


if __name__ == "__main__":
    main()
