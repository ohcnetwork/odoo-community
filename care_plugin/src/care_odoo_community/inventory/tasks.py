from celery import current_app, shared_task

from care_odoo_community.settings import plugin_settings


@shared_task
def send_stock_moves(stock_id):
    from .sync import flush_moves

    if plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return flush_moves(stock_id, refresh_transfers=True)


@shared_task
def sync_odoo_inventory():
    from .sync import sync_inventory

    if plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        return sync_inventory()


@current_app.on_after_finalize.connect
def schedule_inventory_sync(sender, **kwargs):
    if plugin_settings.CARE_ODOO_INVENTORY_SYNC:
        sender.add_periodic_task(60, sync_odoo_inventory.s(), name="care_odoo_community_sync_inventory")
