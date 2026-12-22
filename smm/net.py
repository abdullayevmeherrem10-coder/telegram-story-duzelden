"""Telegram sorğuları üçün dayanıqlı şəbəkə qatı.

PythonAnywhere-də DNS arabir bir neçə saniyəlik cavab vermir
("Temporary failure in name resolution") və ya açıq bağlantı qırılır. Əvvəllər
belə bir an postun itməsinə səbəb olurdu — indi sorğu qısa fasilələrlə təkrarlanır.
"""
import asyncio
import logging

import httpx
from telegram.error import NetworkError
from telegram.request import HTTPXRequest

logger = logging.getLogger(__name__)

RETRY_DELAYS = (2, 5, 15, 30, 60)  # saniyə


class RetryingRequest(HTTPXRequest):
    """Şəbəkə xətasında sorğunu təkrarlayan HTTPXRequest.

    ReadTimeout təkrarlanmır: sorğu artıq Telegram-a çatmış ola bilər və
    təkrar göndəriş ikiqat mesaj yaradar.
    """

    async def do_request(self, *args, **kwargs):
        for delay in (*RETRY_DELAYS, None):
            try:
                return await super().do_request(*args, **kwargs)
            except NetworkError as e:
                cause = e.__cause__
                retryable = (isinstance(cause, httpx.TransportError)
                             and not isinstance(cause, httpx.ReadTimeout))
                if not retryable or delay is None:
                    raise
                logger.warning("Telegram-a qoşulmaq olmadı (%s), %s san sonra "
                               "yenidən cəhd", type(cause).__name__, delay)
                await asyncio.sleep(delay)
