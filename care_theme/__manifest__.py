{
    "name": "CARE Theme",
    "summary": "CARE sign-in, home screen and navigation for Odoo Community",
    "description": """
        Use CARE's colour palette, typography and app launcher in Odoo.
        Find apps and menus with the keyboard. Follow existing Odoo links directly.
        Sign-in methods, session handling, app visibility and access rules stay with Odoo.
    """,
    "version": "20.0.1.1.0",
    "category": "Themes/Backend",
    "author": "Open Healthcare Network",
    "website": "https://github.com/ohcnetwork/odoo-community",
    "license": "LGPL-3",
    "images": ["static/description/home.png", "static/description/signin.png"],
    "depends": ["web"],
    "data": [
        "data/home_action.xml",
        "views/login_templates.xml",
    ],
    "assets": {
        # Scope the design tokens to the web client. Reports and public
        # websites also use the shared primary variables bundle.
        "web.assets_backend": [
            ("before", "web/static/src/scss/primary_variables.scss", "care_theme/static/src/scss/variables.scss"),
            "care_theme/static/src/scss/font.scss",
            "care_theme/static/src/scss/backend.scss",
            "care_theme/static/src/navbar/*",
            "care_theme/static/src/home/*",
        ],
        "web.assets_backend_lazy": [
            ("before", "web/static/src/scss/primary_variables.scss", "care_theme/static/src/scss/variables.scss"),
        ],
        "web.assets_frontend": [
            "care_theme/static/src/scss/font.scss",
            "care_theme/static/src/scss/login.scss",
        ],
    },
    "installable": True,
}
