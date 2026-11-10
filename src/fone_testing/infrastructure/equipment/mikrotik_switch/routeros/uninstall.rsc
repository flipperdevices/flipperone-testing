# Administrator operation. Refuse an active lease or leftover tagged test resources.
:local tag "fo-system-testing/vlan-infrastructure"
:local timer [/tool netwatch find where name="fo-vlan-watchdog"]
:if ([:len $timer]=1) do={
    :local state [:deserialize from=json value=[/tool netwatch get $timer comment] options=json.no-string-conversion]
    :if ([:len ($state->"token")]>0) do={:error "active VLAN lease; release and verify first"}
}
:foreach p in=[/interface bridge port find] do={:if ([:pick [/interface bridge port get $p comment] 0 23]="fo-system-testing/vlan/") do={:error "owned test ports still exist"}}
:foreach v in=[/interface bridge vlan find] do={:if ([:pick [/interface bridge vlan get $v comment] 0 23]="fo-system-testing/vlan/") do={:error "owned VLANs still exist"}}
:foreach name in={"fo-vlan-control";"fo-vlan-gc"} do={
    :local s [/system script find where name=$name]
    :if ([:len $s]=1 && [/system script get $s comment]!=$tag) do={:error "script ownership mismatch"}
}
:local u [/user find where name="fo-vlan-ci"]
:if ([:len $u]=1 && [/user get $u comment]!=$tag) do={:error "account ownership mismatch"}
/tool netwatch remove $timer
/system script remove [find where name="fo-vlan-control"]
/system script remove [find where name="fo-vlan-gc"]
/user remove $u
/user group remove [find where name="fo-vlan-ci"]
:put "FO_VLAN_UNINSTALLED"
