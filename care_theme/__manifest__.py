{
    "name": "Care: Look",
    "summary": "Care's colours and font, a home screen with app icons, and Care's sign-in page",
    "description": """
        - Styles Odoo with the colours, font, corners and spacing of Care's design system
        - Opens on a home screen with an icon for each app, instead of the first app
        - Marks the menu of the screen you are on
        - Changes no other screen's layout, so it can be uninstalled at any time
    """,
    "version": "20.0.1.0.0",
    "category": "Themes/Backend",
    "author": "Open Healthcare Network",
    "license": "LGPL-3",
    "depends": ["web", "auth_signup"],
    "data": [
        "data/home_action.xml",
        "views/login_templates.xml",
    ],
    "assets": {
        "web._assets_primary_variables": [
            ("before", "web/static/src/scss/primary_variables.scss", "care_theme/static/src/scss/variables.scss"),
        ],
        "web.assets_backend": [
            "care_theme/static/src/scss/font.scss",
            "care_theme/static/src/scss/backend.scss",
            "care_theme/static/src/navbar/*",
            "care_theme/static/src/home/*",
        ],
        "web.assets_frontend": [
            "care_theme/static/src/scss/font.scss",
            "care_theme/static/src/scss/login.scss",
        ],
    },
    "installable": True,
}
