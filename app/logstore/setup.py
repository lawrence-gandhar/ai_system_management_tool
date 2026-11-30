from app.core.config import Settings
from app.logstore.maintenance import Maintenance
from app.logstore.pipeline import LogPipeline, configure_logging
from app.logstore.sections import Kind


def start_logging(settings: Settings) -> LogPipeline:
    return configure_logging(
        settings.log_dir,
        level=settings.log_level,
        max_bytes=settings.log_max_file_mb * 1024 * 1024,
        queue_size=settings.log_queue_size,
    )


def build_maintenance(settings: Settings) -> Maintenance:
    retention = dict.fromkeys(Kind, settings.log_retention_days)
    retention[Kind.AUDIT] = settings.log_audit_retention_days
    return Maintenance(settings.log_dir, retention)
