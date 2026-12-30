from odoo.exceptions import AccessError

from ..authentication.authenticate_user import CareError


class CashSessionUtility:
    @staticmethod
    def _counters(env, data):
        if "cash.session" not in env:
            raise CareError("Install the CARE cash sessions add-on first")
        return env["bill.counter"].search(
            [
                ("company_id", "=", env.company.id),
                ("x_care_facility_id", "=", data.facility_external_id),
            ]
        )

    @classmethod
    def _session_domain(cls, env, data):
        return [
            ("counter_id", "in", cls._counters(env, data).ids),
            ("company_id", "=", env.company.id),
        ]

    @classmethod
    def _current(cls, env, data):
        domain = cls._session_domain(env, data)
        return env["cash.session"].search(
            [
                *domain,
                ("counter_id.x_care_id", "=", data.counter_x_care_id),
                ("external_user_id", "=", data.external_user_id),
                ("status", "=", "open"),
            ],
            limit=1,
        )

    @classmethod
    def open_session(cls, env, data):
        counter = cls._counters(env, data).filtered(lambda c: c.x_care_id == data.counter_x_care_id)
        if not counter:
            raise CareError("Configure a billing counter for this location first")
        if cls._current(env, data):
            raise CareError("This cashier already has an open session at this counter")
        session = env["cash.session"].create(
            {
                "external_user_id": data.external_user_id,
                "external_user_name": data.external_user_name,
                "counter_id": counter.id,
                "opening_balance": data.opening_balance,
            }
        )
        return cls._session_to_dict(session)

    @classmethod
    def close_session(cls, env, data):
        session = cls._current(env, data)
        if not session or data.closed_by_ext_id != session.external_user_id:
            raise AccessError("Only this session's cashier can close it")
        session.action_close(data.closed_by_ext_id, data.closed_by_name)
        return cls._session_to_dict(session)

    @classmethod
    def get_current_session(cls, env, data):
        session = cls._current(env, data)
        return cls._session_to_dict(session) if session else None

    @classmethod
    def list_sessions(cls, env, data):
        domain = [*cls._session_domain(env, data), ("external_user_id", "=", data.external_user_id)]
        if data.counter_x_care_id:
            domain.append(("counter_id.x_care_id", "=", data.counter_x_care_id))
        if data.status:
            domain.append(("status", "=", data.status))
        sessions = env["cash.session"].search(
            domain,
            limit=data.limit,
            offset=data.offset,
            order="opened_at desc, id desc",
        )
        return [cls._session_to_dict(s) for s in sessions]

    @classmethod
    def create_transfer(cls, env, data):
        domain = [*cls._session_domain(env, data), ("status", "=", "open")]
        sender = env["cash.session"].search(
            [
                *domain,
                ("external_user_id", "=", data.from_user_id),
                ("counter_id.x_care_id", "=", data.from_counter_x_care_id),
            ],
            limit=1,
        )
        recipient = env["cash.session"].search([*domain, ("id", "=", data.to_session_id)])
        if (
            not sender
            or sender.external_user_id != data.created_by_ext_id
            or not recipient
            or sender == recipient
        ):
            raise AccessError("Invalid sender or recipient")
        transfer = env["cash.transfer"].create(
            {
                "from_session_id": sender.id,
                "to_session_id": recipient.id,
                "amount": data.amount,
                "denominations": data.denominations,
                "created_by_ext_id": data.created_by_ext_id,
                "created_by_name": data.created_by_name,
            }
        )
        return cls._transfer_to_dict(transfer)

    @classmethod
    def _transfer_domain(cls, env, data):
        counters = cls._counters(env, data)
        return [
            ("from_session_id.counter_id", "in", counters.ids),
            ("to_session_id.counter_id", "in", counters.ids),
        ]

    @classmethod
    def resolve_transfer(cls, env, transfer_id, data, decision):
        domain = [*cls._transfer_domain(env, data), ("id", "=", transfer_id)]
        if decision == "cancel":
            domain.extend(
                [
                    ("from_session_id.external_user_id", "=", data.cancelled_by_ext_id),
                    ("from_session_id.counter_id.x_care_id", "=", data.counter_x_care_id),
                ]
            )
        else:
            domain.extend(
                [
                    ("to_session_id", "=", data.session_id),
                    ("to_session_id.external_user_id", "=", data.resolved_by_ext_id),
                    ("to_session_id.counter_id.x_care_id", "=", data.counter_x_care_id),
                ]
            )
        transfer = env["cash.transfer"].search(domain)
        if not transfer:
            raise AccessError("Transfer does not belong to this cashier at the selected counter")
        if decision == "cancel":
            transfer.action_cancel(data.cancelled_by_ext_id, data.cancelled_by_name, data.reason)
        elif decision == "reject":
            transfer.action_reject(data.resolved_by_ext_id, data.resolved_by_name, data.reason)
        else:
            transfer.action_accept(data.resolved_by_ext_id, data.resolved_by_name)
        return cls._transfer_to_dict(transfer)

    @classmethod
    def list_transfers(cls, env, data):
        domain = [
            *cls._transfer_domain(env, data),
            "|",
            ("from_session_id.external_user_id", "=", data.external_user_id),
            ("to_session_id.external_user_id", "=", data.external_user_id),
        ]
        for field in ("from_session_id", "to_session_id", "status"):
            if value := getattr(data, field):
                domain.append((field, "=", value))
        if data.counter_x_care_id:
            domain.extend(
                [
                    "|",
                    ("from_session_id.counter_id.x_care_id", "=", data.counter_x_care_id),
                    ("to_session_id.counter_id.x_care_id", "=", data.counter_x_care_id),
                ]
            )
        transfers = env["cash.transfer"].search(
            domain,
            limit=data.limit,
            offset=data.offset,
            order="created_at desc, id desc",
        )
        return [cls._transfer_to_dict(t) for t in transfers]

    @classmethod
    def get_pending_transfers(cls, env, data):
        session = cls._current(env, data)
        if not session:
            return []
        transfers = env["cash.transfer"].search(
            [
                *cls._transfer_domain(env, data),
                ("to_session_id", "=", session.id),
                ("status", "=", "pending"),
            ],
            order="created_at desc, id desc",
        )
        return [cls._transfer_to_dict(t) for t in transfers]

    @classmethod
    def list_counters(cls, env, data):
        counters = cls._counters(env, data)
        sessions = (
            env["cash.session"]
            .search(
                [
                    ("counter_id", "in", counters.ids),
                    ("status", "=", "open"),
                ]
            )
            .grouped("counter_id")
        )
        result = []
        for counter in counters:
            opened = [
                {
                    "session_id": session.id,
                    "external_user_id": session.external_user_id,
                    "external_user_name": session.external_user_name,
                }
                for session in sessions.get(counter, [])
            ]
            result.append(
                {
                    "id": counter.id,
                    "name": counter.bill_counter,
                    "x_care_id": counter.x_care_id,
                    "is_main_cash": counter.is_main_cash,
                    "open_sessions": opened,
                    "has_open_session": bool(opened),
                    "open_session_count": len(opened),
                }
            )
        return result

    @classmethod
    def _session_to_dict(cls, session):
        """Convert session record to dictionary."""
        return {
            "id": session.id,
            "currency": session.currency_id.name,
            "denominations": session.company_id.care_cash_denominations or [],
            "external_user_id": session.external_user_id,
            "external_user_name": session.external_user_name,
            "counter_id": session.counter_id.id,
            "counter_x_care_id": session.counter_id.x_care_id,
            "counter_name": session.counter_id.bill_counter,
            "status": session.status,
            "opening_balance": session.opening_balance,
            "expected_amount": session.expected_amount,
            "pending_outgoing_amount": session.pending_outgoing_amount,
            "available_balance": session.available_balance,
            "opened_at": session.opened_at.isoformat() if session.opened_at else None,
            "closed_at": session.closed_at.isoformat() if session.closed_at else None,
            "closing_expected": session.closing_expected,
            "closing_declared": session.closing_declared,
            "closing_difference": session.closing_difference,
            "difference_status": session.difference_status,
            "payment_count": session.payment_count,
            "pending_outgoing_count": session.pending_outgoing_count,
            "pending_incoming_count": session.pending_incoming_count,
        }

    @classmethod
    def _transfer_to_dict(cls, transfer):
        """Convert transfer record to dictionary."""
        return {
            "id": transfer.id,
            "from_session_id": transfer.from_session_id.id,
            "from_user_name": transfer.from_user_name or None,
            "from_counter_name": transfer.from_counter_name or None,
            "to_session_id": transfer.to_session_id.id,
            "to_user_name": transfer.to_user_name or None,
            "to_counter_name": transfer.to_counter_name or None,
            "amount": transfer.amount,
            "denominations": transfer.denominations or None,
            "status": transfer.status,
            "created_by_name": transfer.created_by_name or None,
            "created_at": transfer.created_at.isoformat() if transfer.created_at else None,
            "resolved_by_name": transfer.resolved_by_name or None,
            "resolved_at": transfer.resolved_at.isoformat() if transfer.resolved_at else None,
            "reject_reason": transfer.reject_reason or None,
            "journal_entry_id": transfer.journal_entry_id.id if transfer.journal_entry_id else None,
        }
