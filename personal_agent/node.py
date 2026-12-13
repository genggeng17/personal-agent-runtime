"""Outbound, single-user device node. Only the operator supplies roots and MCP config."""

import argparse
import asyncio
import getpass
import hashlib
import json
import os
import stat
from contextlib import AsyncExitStack, ExitStack
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from .catalog import MCP_SERVICES

COMMANDS = ("list_files", "read_file", "search_files", "search_file_content")


def read_text(fd):
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise ValueError
    return os.read(fd, 32768).decode("utf-8", errors="replace")


def files(root, command, path=".", query=""):
    # Walk relative to a pinned directory descriptor. Never follow links, even on rename.
    parts = Path(path).parts
    if Path(path).is_absolute() or any(p.startswith(".") for p in parts):
        raise ValueError
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with ExitStack() as stack:

        def enter(name, parent=None, directory=False):
            fd = os.open(
                name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent
            )
            stack.callback(os.close, fd)
            return fd

        fd = enter(root, directory=True)
        for i, part in enumerate(parts):
            fd = enter(part, fd, i < len(parts) - 1 or command != "read_file")
        if command == "read_file":
            return read_text(fd)
        if command not in COMMANDS:
            raise ValueError
        results = []
        budget = 1000

        def visit(folder, prefix, depth):
            nonlocal budget
            with os.scandir(folder) as entries:
                for e in islice(entries, max(0, budget)):
                    if budget <= 0 or len(results) >= 60:
                        return
                    budget -= 1
                    if e.name.startswith(".") or e.is_symlink():
                        continue
                    name = prefix + e.name
                    directory = e.is_dir(follow_symlinks=False)
                    if not directory and not e.is_file(follow_symlinks=False):
                        continue
                    if command == "list_files" or (
                        command == "search_files"
                        and query.casefold() in e.name.casefold()
                    ):
                        results.append(name + ("/" if directory else ""))
                    if command == "list_files":
                        continue
                    try:
                        if directory and depth < 8:
                            child = os.open(
                                e.name, flags | os.O_DIRECTORY, dir_fd=folder
                            )
                            try:
                                visit(child, name + "/", depth + 1)
                            finally:
                                os.close(child)
                        elif (
                            not directory and command == "search_file_content" and query
                        ):
                            child = os.open(e.name, flags, dir_fd=folder)
                            try:
                                if query.casefold() in read_text(child).casefold():
                                    results.append(name)
                            finally:
                                os.close(child)
                    except OSError:
                        continue

        visit(fd, "", 0)
        return results


async def serve(url, root, config, pair=False):
    u = urlsplit(url)
    if u.scheme != "wss" and not (
        u.scheme == "ws" and u.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("远程连接需要 wss")
    auth = (
        "Pair " + getpass.getpass("请输入一次性配对码：").strip()
        if pair
        else "Bearer " + os.environ["NODE_TOKEN"]
    )
    async with AsyncExitStack() as stack:
        tools = {}
        root_id = hashlib.sha256(
            f"{root}:{root.stat().st_dev}:{root.stat().st_ino}".encode()
        ).hexdigest()
        server = service = ""
        if config:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            raw_config = config.read_bytes()
            cfg = json.loads(raw_config)
            service = cfg.get("service", "")
            if service not in MCP_SERVICES or not set(cfg["allow"]).issubset(
                MCP_SERVICES[service][1]
            ):
                raise ValueError("请配置支持的服务及只读工具，参见设置页")
            server = hashlib.sha256(raw_config).hexdigest()
            streams = await stack.enter_async_context(
                stdio_client(
                    StdioServerParameters(command=cfg["command"], args=cfg["args"])
                )
            )
            session = await stack.enter_async_context(ClientSession(*streams))
            await session.initialize()
            for t in (await session.list_tools()).tools:
                if t.name in cfg["allow"]:
                    tools[t.name] = t.inputSchema
        async for ws in connect(
            url,
            additional_headers={"Authorization": auth},
            max_size=65536,
            proxy=None,
        ):
            try:
                await ws.send(
                    json.dumps(
                        {
                            "tools": tools,
                            "root": root_id,
                            "server": server,
                            "service": service,
                        }
                    )
                )
                async for raw in ws:
                    req = json.loads(raw)
                    try:
                        async with asyncio.timeout(12):
                            cmd = req["command"]
                            if cmd in COMMANDS:
                                result = await asyncio.to_thread(
                                    files, root, cmd, req["path"], req["query"]
                                )
                            elif cmd == "mcp" and req["name"] in tools:
                                reply = await session.call_tool(
                                    req["name"], req["args"]
                                )
                                result = [
                                    x.text[:8000]
                                    for x in reply.content
                                    if x.type == "text"
                                ]
                            else:
                                raise ValueError
                            result = json.dumps(result, ensure_ascii=False)[:16000]
                    except Exception:
                        result = "设备拒绝访问或读取失败"
                    await ws.send(
                        json.dumps(
                            {"id": req["id"], "result": result}, ensure_ascii=False
                        )
                    )
            except ConnectionClosed:
                if not pair:
                    await asyncio.sleep(3)
            if pair:
                print("连接已断开，请在设置中重新配对。")
                return


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("root", type=Path)
    parser.add_argument("--mcp", type=Path)
    parser.add_argument(
        "--pair", action="store_true", help="使用网页设置中的一次性配对码"
    )
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if not root.is_dir() or root in (Path("/"), Path.home()):
        parser.error("请选择专用共享目录")
    try:
        asyncio.run(serve(args.url, root, args.mcp, args.pair))
    except InvalidStatus as exc:
        if args.pair and exc.response.status_code == 403:
            parser.error("配对码无效、已过期或电脑已连接，请检查网页设置")
        raise
