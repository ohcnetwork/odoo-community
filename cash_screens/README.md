# CARE cash management

This optional CARE frontend extension lets cashiers open and close sessions and hand cash to other cashiers.
Install `care_connector` and `cash_denomination` on Odoo Community 20 and the [CARE plugin](../care_plugin) on CARE.
Enable both `CARE_ODOO_BILLING_SYNC=true` and `CARE_ODOO_CASH_SESSIONS=true` in CARE. The page uses the signed-in CARE user and the existing CARE API.

## Install

Use Node.js 22.9 or later.

```bash
npm ci
npm test
npm run typecheck
npm run lint
npm run build
npm run preview
```

Register the remote in the CARE frontend's enabled apps.

```bash
REACT_ENABLED_APPS="ohcnetwork/care_cash_management_fe@localhost:3000/assets/remoteEntry.js"
```

For production, publish `dist` at the root of a dedicated HTTPS origin. Serve both
`/assets/remoteEntry.js` and `/locale/en.json` with CORS access for the CARE frontend origin.
Replace `localhost:3000` with the production hostname. Keep the plugin name `care_cash_management_fe`
so CARE can resolve the translation namespace.

## Configure

Create counters in Odoo under Invoicing → Cash Management → Bill Counters. Match the CARE facility and location IDs.
Under Settings → Companies → CARE Cash, select separate journals for counter and main cash if you use a central till.
Enter comma-separated denomination values to enable counting notes and coins, or leave the field empty for amount-only
handovers. Set CARE accounting precision to match the Odoo company currency. Resolve pending transfers before closing.
