# Cash screens

Adds a **Cash Management** page to the billing menu of [Care](https://github.com/ohcnetwork/care_fe): cashiers open and
close their cash session, count the notes, and hand cash over to each other. The sessions are kept in Odoo. It covers
the cash part of NABH OE FPM.3.e.

It is a copy of [care_cash_management_fe](https://github.com/ohcnetwork/care_cash_management_fe), changed to use
[care_plugin](../care_plugin) instead of the Enterprise plugin. Use one or the other.

## Run it

Needs Node.js 22.9 or later, and Care with `care_plugin` installed.

```bash
npm ci
npm run build
npm run preview    # serves it on port 3000
```

Add it to the plugins of care_fe, where the first part is only a name:

```bash
REACT_ENABLED_APPS="ohcnetwork/care_cash_management_fe@localhost:3000/assets/remoteEntry.js"
```

For real use, serve the `dist` folder as static files and put its address there.

## Counters

Each billing counter in Odoo belongs to a location in Care. Care's payments create the counter when they first use a
location. To add one before that, go to Cash Management > Bill Counter in Odoo's Accounting app, leave the cashier empty
and enter the ID of the location in Care.
