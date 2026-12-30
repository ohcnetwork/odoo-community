# Hospital shift rehearsal

**CARE plugin 0.5.1 · Odoo Community 20 · PostgreSQL 17 · fictional data**

**Recommendation — run a supervised pilot first.** The transfer holds protected the same units against competing withdrawals in this exercise. A patient issue can still be accepted in CARE before Odoo acknowledges it. Treat a failed posting as a reconciliation task, and never re-enter the same patient handover as a new dispense.

## A shift across three stores

The CARE screens used a demonstration administrator. Permissions were exercised separately through the CARE REST API with non-administrator roles. The browser used the real CARE frontend and API with a local Odoo server. Workers ran in eager mode and inventory refreshes were triggered explicitly. Timings are illustrative.

| Step | Central free | Ward free | Emergency free | Reserved in Odoo |
| --- | ---: | ---: | ---: | ---: |
| Start with lot RX-BOX-1 from two strips of ten | 20 | 0 | 0 | 0 |
| Disconnect Odoo and try to dispatch five to emergency | 20 | 0 | 0 | 0 |
| Reconnect and retry | 15 | 0 | 0 | 5 |
| Abandon the order and confirm the release | 20 | 0 | 0 | 0 |
| Save the six-unit ward delivery, with the order header still in draft | 14 | 0 | 0 | 6 |
| Try to receive as damaged | 14 | 0 | 0 | 6 |
| Correct the test selection to normal and refresh after receipt | 14 | 6 | 0 | 0 |
| Start another delivery of two from the ward | 14 | 4 | 0 | 2 |
| Receive at emergency and refresh | 14 | 4 | 2 | 0 |

All 20 loose units were accounted for and no stock event was pending. The damaged selection was a simulation. Quarantine genuinely damaged goods and reconcile them with stores in Odoo. Never mark them normal to get around a rejection.

## Findings fixed in this release

| Role and exercise | Observed before the fix | Verified behavior |
| --- | --- | --- |
| Pharmacist selects an unrelated patient's dispense order, or moves a dispense to another counter's order | The CARE API accepted both requests | New and replacement orders must match the patient, facility and dispensing location. A valid order change leaves one stock debit. |
| Pharmacist prepares against a stopped, cancelled, on-hold or do-not-perform medication request | The API recorded the issue | A linked request must be active and permit dispensing. A stop between preparation and completion blocks handover. Cancellation still reverses the debit. |
| Pharmacist picks a different product | An unexplained substitution went through | When the request specifies a product, a different one needs a recorded substitution type and reason. A documented substitution and partial fills work. |
| Storekeeper sets an Odoo removal date before printed expiry | The connector still offered the lot and allowed it to be issued | Both sides check the removal date separately. The last known date applies between refreshes, including completion after preparation. Conflicting dates reject the snapshot. |
| Buyer returns one of two boxes of twelve ampoules | Odoo routed the vendor return back to the same shelf | A native return leaves one box received and twelve units available. The upgrade fills missing return operations and preserves configured routes. |

## Other exercises

| Team | Exercise and result |
| --- | --- |
| Central stores | Repeated receipts on two shelves kept their individual balances. An unconfirmed expiry did not hide unrelated stock. A recall or expiry in transit prevented ordinary completion in Odoo. Scrapping held units was blocked. |
| Dispatchers | Two concurrent Odoo reservation requests each tried to take 14 of 20. One succeeded and six units stayed available. Duplicate events reused the original move. An aborted CARE transaction left a reservation that reconciliation released. A disconnected dispatch created no line. |
| Counter staff | Read-only and sibling-location users could not change the dispense. A dispenser without return permissions could not accept a return. An unauthorized transfer created no hold. A foreign encounter could not reuse another patient's request. |
| Returns desk | Checked wrong patient, excessive quantity, condition, split returns, reversals and pending credits. A replayed issue and the sequence of dispense, return, reversal and cancellation took a ten-unit balance through 6, 9, 6 and 10. |
| Cashier | Four units at 2.10 generated an 8.40 charge rounded to 8 in the whole-unit test company. Tender 5 less change 2 contributed 3. Odoo rejected a payment of 6 against the remaining 5. A bank payment of 5 settled the bill. Returns of one and three units paid out 2 and 6, restoring all ten units. |
| Accountant | CARE recorded a cancellation of a reconciled bank payment. Odoo rejected it and CARE flagged the pending event. On the test copy, removing the match reopened the invoice with 5 due. Replaying the cancellation twice returned the same cancelled payment and balanced journal entries. Review before unreconciling. Use a credit and refund for a genuine return. |
| Purchasing | The CARE purchase form was visible, but submitting a vendor order at a linked store was rejected. Use **Purchase** in Odoo. |
| Downtime team | Disconnected the Odoo client with a fresh CARE snapshot. A two-unit patient dispense returned success, leaving 18 locally and 20 in Odoo. Once the failed post was recorded, a second dispense was blocked. Reconnecting and retrying the queued event left both systems at 18. Cancelling restored 20. |

## Pilot decisions and remaining risks

1. **Patient handover during an outage.** Transfer reservations are synchronous. Patient issues are queued. A pending or delayed worker leaves a window for competing Odoo activity. Designate one issuing system for the shelf, suspend competing withdrawals during outages, reconcile failed postings and test actual network and worker failures. A hospital requiring confirmation before every handover needs an additional patient reservation step.
2. **What staff see.** The ward order said “Items updated to stock” before inventory changed from zero to six on the next confirmed snapshot. Opening the purchase form also wasted time before the server blocked it. The same 9 April 2027 expiry appeared as “4/9/2027” in the US-locale inventory screen and “09/04/2027” in delivery details. Verify actual availability before dispensing, restrict purchasing permissions and check the date format during the pilot.
3. **Clinical oversight.** An issue can omit a medication request. The plugin does not enforce prescription-only status, therapeutic equivalence, dose limits or repeat-fill approvals. Check the prescription and patient at handover. Review historical exceptions with pharmacy leadership. A store hold protects the units in transit. Two separate orders can still be created for the same patient.
4. **Staff separation.** Rehearse the hospital's actual role matrix with two staff logins, including emergency cover and after-hours exceptions. The tested permissions do not enforce two different people for dispatch and receipt. Review draft holds at shift change. Cancelling an unneeded delivery releases its reservation.
5. **Local acceptance.** Test Indian tax configuration, rounding, controlled-drug procedures, damaged and short physical deliveries, barcode scanners, cold-chain exceptions, real cash shifts, period close, multiple facilities, database recovery and peak load with the hospital team. These are outside this rehearsal.

## Reproduce on disposable databases

- [Pharmacy API tests](../care_plugin/src/care_odoo_community/tests/test_pharmacy_api.py) exercise CARE role checks with the Odoo reservation response simulated. [Warehouse tests](../care_inventory/tests/test_hospital.py) use native Odoo stock operations.
- Follow the [inventory test instructions](inventory-care.md) for the [automatic supply exercise](../tests/automatic_supply.py), [linked stock tests](../care_plugin/src/care_odoo_community/tests/test_inventory_live.py) and [cashier exercise](../care_plugin/src/care_odoo_community/tests/test_cashier_live.py). Use disposable PostgreSQL databases, a working Redis instance and a local Odoo server. These exercises create real test stock moves and accounting entries.
- The packaged CARE suite passed 133 tests with five opt-in live cases skipped. All 31 Odoo inventory tests passed. Separate live runs covered the automatic supply cycle, the inventory fixture in standalone and paired modes, and split tender. Additional billing-only and service catalog checks ran on the previous 0.5.0 CARE wheel. The accountant's manual recovery replay used the Odoo endpoint after the CARE test rolled back.
- Review the [upgrade plan](upgrade.md) before applying these changes. The tests used fictional records in isolated databases.
