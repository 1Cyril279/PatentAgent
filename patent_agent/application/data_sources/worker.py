"""Independent local scheduler. This process never runs web startup recovery."""

import asyncio
from pathlib import Path

from patent_agent.application.services import DatasetImportService
from patent_agent.infrastructure import AppContainer, AppSettings
from patent_agent.security.data_paths import validate_input_dir
from storage.conversation_store import ConversationStore

from .hub import Hub


async def main():
    settings = AppSettings.from_env(Path.cwd())
    container = AppContainer(settings)
    container.conversation_store = ConversationStore(settings.session_db)
    container.dataset_service = DatasetImportService()
    container.store = container.dataset_service.load(
        validate_input_dir(settings.input_dir, settings.data_root), "auto"
    )
    await Hub(container).loop(service=True)


if __name__ == "__main__":
    asyncio.run(main())
