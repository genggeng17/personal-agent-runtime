"""Isolated read-only connector trial. No account or polling enabled at startup."""

from email.utils import parseaddr

from ..runtime.store import atomic, require


class MailTrial:
    def __init__(self, runtime, account, sender):
        self.runtime = runtime
        self.key = account + "|" + sender.casefold()
        self.sender = sender.casefold()

    @atomic
    def _commit(self, previous, messages, cursor, status):
        r = self.runtime
        require(r.find("mail_sync", self.key) == previous, "已由另一轮同步更新")
        accepted = []
        for msg in messages:
            if parseaddr(msg["from"])[1].casefold() != self.sender:
                continue
            key = self.key + "|" + msg["id"]
            if r.find("mail_ref", key):
                continue
            # Only opaque references and timestamps enter the trial store.
            r.put("mail_ref", dict(id=key, at=msg["at"]), "MailObserved")
            accepted.append(msg["id"])
        r.put("mail_sync", dict(id=self.key, cursor=cursor, status=status), "MailSync")
        return accepted

    @property
    def db(self):
        return self.runtime.db

    async def poll(self, reader):
        previous = self.runtime.find("mail_sync", self.key)
        cursor = previous["cursor"] if previous else None
        try:
            messages, next_cursor = await reader(self.sender, cursor)
        except PermissionError:
            return self._commit(previous, [], cursor, "reauthorize")
        return self._commit(previous, messages, next_cursor, "ready")
