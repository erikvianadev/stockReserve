"""Delivery adapters; all reservation and stock transitions belong to RES-003."""
import logging
from time import monotonic

import psycopg
from celery import shared_task
from django.db import OperationalError, connection
from django.utils import timezone
from kombu.exceptions import OperationalError as PublishError

from inventory.models import Reservation
from inventory.services import (
    ReservationConflictError, ReservationStockError, expire_reservation,
)

logger = logging.getLogger(__name__)
BATCH_SIZE = 100
TRANSIENT_SQLSTATES = frozenset({
    '08001', '08003', '08006', '57P01', '57P02', '57P03', '40001', '40P01',
})


def is_transient_database_error(error):
    """Classify after atomic rollback; never match localized error messages."""
    cause = error.__cause__
    if not isinstance(cause, psycopg.OperationalError):
        return False
    if cause.sqlstate:
        return cause.sqlstate in TRANSIENT_SQLSTATES
    # A connection probe is deliberately restricted to uncoded driver errors.
    # Do not probe/reconnect within an active caller transaction.
    if connection.in_atomic_block:
        return False
    connection.close()
    try:
        connection.ensure_connection()
    except OperationalError:
        return True
    return False


def retry_database_error(task, error):
    if is_transient_database_error(error) and task.request.retries < 1:
        logger.warning('database_retry task_id=%s retries=%s failure=%s',
                       task.request.id, task.request.retries, type(error).__name__)
        raise task.retry(exc=error, countdown=15, max_retries=1)
    raise error


@shared_task(bind=True, acks_late=True, max_retries=1,
             soft_time_limit=240, time_limit=270)
def dispatch_expired_reservations(self):
    cutoff = timezone.now()
    started = monotonic()
    cursor = 0
    examined = published = failures = 0
    outcome = 'completed'
    logger.info('dispatch_start task_id=%s cutoff=%s retries=%s',
                self.request.id, cutoff.isoformat(), self.request.retries)
    try:
        while True:
            ids = list(Reservation.objects.filter(
                status=Reservation.Status.PENDING, expires_at__lte=cutoff,
                pk__gt=cursor,
            ).order_by('pk').values_list('pk', flat=True)[:BATCH_SIZE])
            examined += len(ids)
            if not ids:
                break
            for reservation_id in ids:
                try:
                    expire_reservation_task.apply_async(args=[reservation_id], retry=False)
                except PublishError:
                    failures += 1
                    logger.exception('dispatch_publish_failed task_id=%s reservation_id=%s',
                                     self.request.id, reservation_id)
                    raise
                published += 1
            cursor = ids[-1]
    except OperationalError as error:
        outcome = 'database_failure'
        logger.exception('dispatch_database_failed task_id=%s', self.request.id)
        retry_database_error(self, error)
    except Exception:
        outcome = 'failed'
        logger.exception('dispatch_failed task_id=%s', self.request.id)
        raise
    finally:
        logger.info(
            'dispatch_end task_id=%s cutoff=%s examined=%s published=%s '
            'publication_failures=%s duration_seconds=%.3f outcome=%s',
            self.request.id, cutoff.isoformat(), examined, published, failures,
            monotonic() - started, outcome,
        )
    return {'examined': examined, 'published': published, 'publication_failures': failures}


@shared_task(bind=True, acks_late=True, max_retries=1,
             soft_time_limit=30, time_limit=60)
def expire_reservation_task(self, reservation_id):
    context = (self.request.id, reservation_id, self.request.retries)
    logger.info('expiry_start task_id=%s reservation_id=%s retries=%s', *context)
    try:
        reservation = expire_reservation(reservation_id)
    except Reservation.DoesNotExist:
        logger.warning('expiry_missing task_id=%s reservation_id=%s retries=%s', *context)
        return {'outcome': 'missing', 'reservation_id': reservation_id}
    except ReservationConflictError as error:
        logger.info('expiry_conflict task_id=%s reservation_id=%s retries=%s status=%s',
                    *context, error.status)
        return {'outcome': 'conflict', 'status': error.status}
    except OperationalError as error:
        logger.exception('expiry_database_failed task_id=%s reservation_id=%s retries=%s',
                         *context)
        retry_database_error(self, error)
    except ReservationStockError:
        logger.exception('expiry_stock_failed task_id=%s reservation_id=%s retries=%s',
                         *context)
        raise
    except Exception:
        logger.exception('expiry_failed task_id=%s reservation_id=%s retries=%s', *context)
        raise
    # EXPIRED includes idempotent replays: the service does not report whether
    # this particular invocation performed the transition.
    logger.info('expiry_end task_id=%s reservation_id=%s retries=%s status=%s',
                *context, reservation.status)
    return {'outcome': 'completed', 'status': reservation.status}
