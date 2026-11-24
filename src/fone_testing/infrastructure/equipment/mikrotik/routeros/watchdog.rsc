# policy=read,write,test; dont-require-permissions=no; Netwatch every 15s.
# A reboot invalidates the previous lease even if its wall-clock TTL remains.
:if ([/system script job print count-only where script="fo-wifi-control"]>0) do={:return 0}
:if ([/system script job print count-only where script="fo-wifi-gc"]>1) do={:return 0}
:local timer [/tool netwatch find where name="fo-wifi-watchdog"]
:local state [:deserialize from=json value=[/tool netwatch get $timer comment] options=json.no-string-conversion]
:local token ($state->"token")
:if ([:len $token]=0) do={:return 0}
:if ([:len $token]!=32 || !($token ~ "^[0-9a-f]+\$")) do={:error "invalid Wi-Fi watchdog state"}
:local uptime [:tonum [/system resource get uptime]]
:if (($state->"expires")>[:tonum [:timestamp]] && ($state->"uptime")<=$uptime && ($state->"until")>$uptime) do={:return 0}
:local prefix ("fo-wifi-" . [:pick $token 0 8] . "-")
:local tag ("fo-system-testing/wifi/" . $token)
:foreach apId in=[/interface wifi find where comment=$tag] do={
    :local apName [/interface wifi get $apId name]
    :local parent [/interface wifi get $apId master-interface]
    :if ([:pick $apName 0 [:len $prefix]]!=$prefix || [/interface wifi get $apId master] || !($parent="wifi1" || $parent="wifi2")) do={:error "Wi-Fi watchdog ownership mismatch"}
    /interface wifi remove $apId
}
/ip dhcp-server lease remove [find where server="fo-wifi-test" and dynamic]
:local staName ("fo-sta-" . [:pick $token 0 8])
:local vrfName ("fo-vrf-" . [:pick $token 0 8])
:local staTag ("fo-system-testing/station/" . $token)
:local sta [/interface wifi find where name=$staName and comment=$staTag and master=no]
:if ([:len $sta]>0) do={/interface wifi disable $sta}
/ip dhcp-client remove [find where interface=$staName and comment=$staTag]
/ip firewall filter remove [find where comment=$staTag]
/ipv6 firewall filter remove [find where comment=$staTag]
/ip vrf remove [find where name=$vrfName and comment=$staTag]
:if ([:len $sta]>0) do={/interface wifi remove $sta}
:local apxTag ("fo-system-testing/ap-exchange/" . $token)
/ip firewall filter remove [find where comment=$apxTag]
/tool netwatch set $timer comment="{\"token\":\"\"}"
:log info "fo-system-testing: expired Wi-Fi lease cleaned"
