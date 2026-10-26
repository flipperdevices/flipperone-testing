# Administrator-only removal of the permanent test scaffold, after all leases end.
# Refuse drift/active use instead of deleting resources by name alone.
{
:local tag "fo-system-testing/wifi-infrastructure"
:local timer [/tool netwatch find where name="fo-wifi-watchdog"]
:if ([:len $timer]>0) do={
    :local state [:deserialize from=json value=[/tool netwatch get $timer comment] options=json.no-string-conversion]
    :if ([:len ($state->"token")]>0) do={:error "active Wi-Fi lease; release or wait for watchdog"}
    :if ([/tool netwatch get $timer test-script]!="/system script run fo-wifi-gc use-script-permissions") do={:error "watchdog configuration drift"}
}
:local bridge [/interface bridge find where name="fo-wifi-test"]
:if ([:len $bridge]>0) do={
    :if ([/interface bridge get $bridge comment]!=$tag || [:len [/interface bridge port find where bridge="fo-wifi-test"]]>0) do={:error "bridge in use or configuration drift"}
}
:local user [/user find where name="fo-wifi-ci"]
:if ([:len $user]>0) do={
    :if ([/user get $user comment]!=$tag) do={:error "CI account ownership mismatch"}
    /user remove $user
}
:if ([:len [/user find where group="fo-wifi-ci"]]>0) do={:error "CI group used by another account"}
/user group remove [find where name="fo-wifi-ci"]
/tool netwatch remove $timer
/system script remove [find where comment=$tag and name="fo-wifi-control"]
/system script remove [find where comment=$tag and name="fo-wifi-gc"]
/ip firewall filter remove [find where comment=$tag]
/ipv6 firewall filter remove [find where comment=$tag]
/ip dhcp-server remove [find where name="fo-wifi-test" and comment=$tag]
/ip dhcp-server network remove [find where address="172.31.250.0/24" and comment=$tag]
/ip pool remove [find where name="fo-wifi-test" and comment=$tag]
/ip address remove [find where interface="fo-wifi-test" and comment=$tag]
/interface bridge remove $bridge
:put "FO_WIFI_UNINSTALLED"
}
