CARE for India
==============

Install this optional module after CARE Connector and Odoo's Indian
accounting localization. Select the Indian fiscal country and configure
the chart of accounts, GST registration, currency and price inclusion
before sending a test invoice. Other fiscal countries keep their normal
sales tax lookup.

Domestic sales
--------------

* Use the CARE tax code GST or IGST and the total percentage, or send
  equal CGST and SGST percentages. A split of 6 and 6 selects the
  domestic 12 percent GST sales group. The code takes precedence over
  the display name.
* The chart record and its actual tax components must match. Missing,
  inactive or mixed GST configurations require review. The connector
  leaves purchase taxes alone.
* A zero rate can represent several classifications. Choose the CARE
  zero GST sales tax on the company form only if one classification
  covers all imported zero GST charges. Review mixed cases separately.

Identifiers and payments
------------------------

Maintain HSN/SAC codes and PAN in Odoo. An authorized import may also
provide the optional fields ``hsn`` on a service product and ``pan`` on
a partner. Pass identifiers as strings to preserve leading zeroes.
The CARE plug does not infer either field from other identifiers.

To record an existing UPI payment or refund, assign the CARE code UPI
to one bank payment method for each required direction in the company.
The source deployment must supply the ``upi`` method. This module
does not initiate bank transfers, submit returns or provide e-invoicing.
Confirm the final invoice and tax report with an accountant.
