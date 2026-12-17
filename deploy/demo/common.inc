DynamicUser=yes
User=@web_unit@
WorkingDirectory=@root@/current/scripts
Environment=KG_SEARCH=demo KG_SEARCH_SOCKET=/run/@runtime_dir@/query.sock
Environment=KG_DB_PORT=@db_port@ KG_DB_NAME=@database@ KG_DB_USER=@reader@
Environment=PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=@root@/ops
LoadCredential=database:@credentials_dir@/database
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
UMask=0077
