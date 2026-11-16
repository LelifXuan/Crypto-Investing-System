"""Reuse verified immutable inputs only within one bounded research read."""

import asyncio
from collections import OrderedDict


class ResearchInputScope:
    """Share at most four histories across current and previous daily/4H inputs.

    This is not a publication or availability cache: snapshot lookup and its
    known-time checks always reach the original reader. A new top-level read
    must verify archive bytes again, including deletion or corruption.
    """

    def __init__(self, publications):
        self.publications = publications
        self._histories = OrderedDict()
        self._history_lock = asyncio.Lock()

    @property
    def database(self):
        return self.publications.database

    @property
    def documents(self):
        return self.publications.documents

    async def snapshot(self, snapshot_id, *, as_of=None):
        return await self.publications.snapshot(snapshot_id, as_of=as_of)

    async def history(self, snapshot):
        # Include the complete contract, not just an ID: a changed archive or
        # analysis attached to an otherwise identical ID cannot borrow a hit.
        key = snapshot.model_dump_json()
        async with self._history_lock:
            if key not in self._histories:
                history = await self.publications.history(snapshot)
                self._histories[key] = history
                if len(self._histories) > 4:
                    self._histories.popitem(last=False)
            self._histories.move_to_end(key)
            return self._histories[key]


def input_scope(publications):
    # Depth-one historical reconstruction borrows its parent's scope. Nothing
    # is stored on the shared publication service or survives the owning read.
    return (
        publications
        if isinstance(publications, ResearchInputScope)
        else ResearchInputScope(publications)
    )
