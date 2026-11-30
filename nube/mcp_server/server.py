"""
Servidor MCP de GuardLife: las herramientas del agente (guardlife_ai/tools.py)
para cualquier cliente MCP (Nexent / ModelEngine, la plataforma de agentes de
Huawei Cloud, Claude Desktop, etc.).

  python nube/mcp_server/server.py                       # stdio (lo lanza el cliente)
  python nube/mcp_server/server.py --http --port 8765    # streamable HTTP en /mcp

Lee lo mismo que escribe el puente:
  GUARDLIFE_HISTORY    historial JSONL          (por defecto guardlife_historial.jsonl)
  GUARDLIFE_STATE      incidentes               (por defecto guardlife_incidentes.json)
  GUARDLIFE_COMMANDS   cola de comandos al collar, que vacía el puente (guardlife_comandos.json)
  GUARDLIFE_CONTACTS / TELEGRAM_CHAT_ID, TELEGRAM_BOT_TOKEN   para avisar cuando alguien atiende
  OBS_BUCKET, OBS_SERVER, OBS_AK, OBS_SK                       en la nube, historial e incidentes en OBS

Necesita el SDK de MCP: pip install "mcp>=1.9" (anda con 1.x y 2.x).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from guardlife_ai.escalation import Escalator, JsonFileStore, ObsStore, parse_contacts  # noqa: E402
from guardlife_ai.history import JsonlHistory, ObsHistory  # noqa: E402
from guardlife_ai.notify import telegram_sender  # noqa: E402
from guardlife_ai.tools import CommandQueue, GuardLifeTools  # noqa: E402

INSTRUCTIONS = (
    "Herramientas de GuardLife, un collar que detecta caídas. Sirven para responder preguntas de los "
    "cuidadores con datos reales (eventos, alertas, tiempos de respuesta) y para ejecutar lo que el "
    "cuidador pida explícitamente. Ninguna decide si se manda una alerta: eso es automático. "
    "pausar_nodo deja al collar sin detección de caídas: pedí confirmación antes de llamarla con confirmar=true."
)


def build_tools_from_env() -> GuardLifeTools:
    env = os.environ.get
    bucket = env("OBS_BUCKET")
    if bucket:
        creds = (env("OBS_SERVER"), env("OBS_AK"), env("OBS_SK"), env("OBS_TOKEN"))
        history = ObsHistory(bucket, env("OBS_HISTORY_PREFIX", "guardlife/history"), *creds)
        state = ObsStore(bucket, env("OBS_KEY", "guardlife/incidents.json"), *creds)
        commands = None  # desde la nube todavía no hay camino hacia el Master
    else:
        history = JsonlHistory(env("GUARDLIFE_HISTORY", "guardlife_historial.jsonl"))
        state = JsonFileStore(env("GUARDLIFE_STATE", "guardlife_incidentes.json"))
        commands = CommandQueue(JsonFileStore(env("GUARDLIFE_COMMANDS", "guardlife_comandos.json")))
    contacts = parse_contacts(env("GUARDLIFE_CONTACTS") or env("TELEGRAM_CHAT_ID"))
    escalator = Escalator(contacts, telegram_sender(env("TELEGRAM_BOT_TOKEN")), state,
                          float(env("ESCALATE_AFTER_S", "120"))) if contacts else None
    return GuardLifeTools(history, escalator, commands.push if commands else None)


def build_server(tools: GuardLifeTools):
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp 2.x
    except ImportError:
        from mcp.server.fastmcp import FastMCP as Server  # mcp 1.x

    srv = Server("guardlife", instructions=INSTRUCTIONS)

    @srv.tool()
    def listar_nodos() -> dict:
        """Dispositivos conocidos: último contacto, si el enlace está bien, si la detección está activa
        y cuántas alertas sin atender tiene."""
        return tools.listar_nodos()

    @srv.tool()
    def eventos_recientes(horas: float = 24, incluir_todo: bool = False) -> dict:
        """Lo que pasó en las últimas `horas`: impactos analizados por la IA, SOS, cortes de enlace y pausas.
        incluir_todo=true suma los pasos intermedios de la máquina de estados del collar."""
        return tools.eventos_recientes(horas, incluir_todo)

    @srv.tool()
    def detalle_evento(id: str) -> dict:
        """Un evento con sus valores (pico de impacto, giro, inclinación), la probabilidad del modelo y la alerta
        que generó, si generó una."""
        return tools.detalle_evento(id)

    @srv.tool()
    def incidentes(horas: float = 168, solo_abiertos: bool = False) -> dict:
        """Alertas enviadas a los contactos (caídas y SOS), su estado y quién las atendió."""
        return tools.incidentes(horas, solo_abiertos)

    @srv.tool()
    def reporte_incidente(id: str) -> dict:
        """Reporte de una alerta: qué la disparó, confianza del modelo, a quién se avisó y en qué orden,
        cuánto tardaron en responder y si hubo cortes de enlace cerca."""
        return tools.reporte_incidente(id)

    @srv.tool()
    def resumen(dias: float = 7) -> dict:
        """Números de un período: impactos, caídas, descartes de la IA, SOS, cortes de enlace, pausas y
        tiempos de respuesta de los contactos."""
        return tools.resumen(dias)

    @srv.tool()
    def reconocer_alerta(id: str, quien: str) -> dict:
        """Marca una alerta como atendida por `quien` y frena el escalamiento. Solo si el cuidador lo pide."""
        return tools.reconocer_alerta(id, quien)

    @srv.tool()
    def cerrar_alerta(id: str, quien: str) -> dict:
        """Marca una alerta como resuelta y apaga la alerta del collar. Solo si el cuidador lo pide."""
        return tools.cerrar_alerta(id, quien)

    @srv.tool()
    def pausar_nodo(confirmar: bool = False) -> dict:
        """Pausa la detección de caídas (el SOS sigue andando). Sin confirmar=true solo devuelve la advertencia:
        mostrásela al cuidador y llamala con confirmar=true únicamente si confirma."""
        return tools.pausar_nodo(confirmar)

    @srv.tool()
    def activar_nodo() -> dict:
        """Activa la detección de caídas del collar."""
        return tools.activar_nodo()

    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--http", action="store_true", help="streamable HTTP en vez de stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    srv = build_server(build_tools_from_env())
    if not args.http:
        srv.run(transport="stdio")
        return
    try:
        srv.run(transport="streamable-http", host=args.host, port=args.port)  # mcp 2.x
    except TypeError:
        srv.settings.host, srv.settings.port = args.host, args.port  # mcp 1.x
        srv.run(transport="streamable-http")


if __name__ == "__main__":
    main()
