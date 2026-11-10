:if ([/system script job print count-only where script="fo-vlan-control"]>0 || [/system script job print count-only where script="fo-vlan-gc"]>1) do={:return 0}
:local timer [/tool netwatch find where name="fo-vlan-watchdog"]
:local state [:deserialize from=json value=[/tool netwatch get $timer comment] options=json.no-string-conversion]
:if ([:len ($state->"token")]=0) do={:return 0}
:local uptime [:tonum [/system resource get uptime]]
:if (($state->"expires")>[:tonum [:timestamp]] && ($state->"uptime")<=$uptime && ($state->"until")>$uptime) do={:return 0}
:local restored [$cleanup state=$state timer=$timer bridge=$bridge trunk=$trunk allowed=$allowed first=$first last=$last membership=$membership]
:if (!$restored) do={:error "VLAN cleanup did not restore state"}
:log info "fo-system-testing: expired VLAN lease cleaned"
