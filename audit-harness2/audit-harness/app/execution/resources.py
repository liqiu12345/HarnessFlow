"""Reap only this instance's labeled attempt resources; retain evidence and declared data."""

import asyncio

import docker
from app.execution.context import instance_id
from app.utils.time import utc_now


def cleanup_sync(settings, execution_id, *, docker_required=True):
    result = {"status": "passed", "deleted": [], "retained": [], "errors": []}
    if docker_required:
        cleanup_docker(settings, execution_id, result)
    else:
        result["docker"] = {"status": "not_required", "reason": "existing environment"}
    # Transient authentication input is never needed for reviewing a stopped task.
    evidence = settings.evidence_root
    if evidence.exists():
        for manifest in evidence.glob("*/*/manifest.json"):
            import json

            from app.security.files import read_private

            try:
                binding = json.loads(read_private(manifest))["binding"]
                if binding.get("execution_id") == execution_id:
                    (manifest.parent / "input/worker.json").unlink(missing_ok=True)
            except OSError:
                result["errors"].append({"type": "credentials", "id": str(manifest.parent)})
            except (ValueError, KeyError):
                continue
    import shutil

    for scratch in settings.workspace_root.glob("*/executions/" + execution_id + "/scratch"):
        try:
            shutil.rmtree(scratch)
        except FileNotFoundError:
            pass
        except OSError:
            result["errors"].append({"type": "scratch", "id": str(scratch)})
    if result["errors"]:
        result["status"] = "failed"
    result["checked_at"] = utc_now().isoformat()
    return result


async def cleanup(settings, execution_id, *, request=None):
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                cleanup_sync,
                settings,
                execution_id,
                docker_required=(request or {}).get("environment", {}).get("mode") != "existing",
            ),
            settings.worker_cleanup_seconds,
        )
    except Exception as exc:
        return {"status": "failed", "errors": [type(exc).__name__]}


def cleanup_docker(settings, execution_id, result):
    filters = {
        "label": [
            f"audit-harness.instance={instance_id(settings)}",
            f"audit-harness.execution={execution_id}",
        ]
    }
    client = None
    try:
        client = docker.from_env(timeout=min(5, settings.worker_cleanup_seconds))
        for kind in ("containers", "networks", "volumes"):
            manager = getattr(client, kind)
            items = manager.list(filters=filters, **({"all": True} if kind == "containers" else {}))
            for item in items:
                identity = item.name if kind == "volumes" else item.id
                if (
                    kind == "volumes"
                    and (item.attrs.get("Labels") or {}).get("audit-harness.retain") == "true"
                ):
                    result["retained"].append(identity)
                    continue
                try:
                    item.remove(**({"force": True, "v": True} if kind == "containers" else {}))
                    result["deleted"].append({"type": kind, "id": identity})
                except docker.errors.NotFound:
                    pass
                except Exception:
                    result["errors"].append({"type": kind, "id": identity})
    except Exception as exc:
        result["errors"].append({"type": "discovery", "error": type(exc).__name__})
    finally:
        if client is not None:
            try:
                client.close()
            except Exception as exc:
                result["errors"].append({"type": "docker_client", "error": type(exc).__name__})
