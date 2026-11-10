:local bridge __BRIDGE__
:local trunk __TRUNK__
:local allowed [:deserialize from=json value=__ACCESS__ options=json.no-string-conversion]
:local taggedAllowed [:deserialize from=json value=__TRUNKS__ options=json.no-string-conversion]
:local first __FIRST__
:local last __LAST__
:local membership do={
    :local rows [:toarray ""]
    :foreach v in=[/interface bridge vlan find where dynamic=no and bridge=$bridge] do={
        :if ([:len $exclude]>0 && [/interface bridge vlan get $v comment]=$exclude) do={:continue}
        :local tagged [/interface bridge vlan get $v tagged]
        :local untagged [/interface bridge vlan get $v untagged]
        :local t false
        :local u false
        :foreach p in=$tagged do={:if ($p=$port) do={:set t true}}
        :foreach p in=$untagged do={:if ($p=$port) do={:set u true}}
        :if ($t || $u) do={:set rows ($rows,{{ids=[:tostr [/interface bridge vlan get $v vlan-ids]];tagged=$t;untagged=$u}})}
    }
    :return [:serialize to=json value=$rows options=json.no-string-conversion]
}
:local cleanup do={
    :local token ($state->"token")
    :if ([:len $token]!=32 || !($token ~ "^[0-9a-f]+\$")) do={:error "invalid cleanup owner"}
    :local tag ("fo-system-testing/vlan/" . $token)
    :foreach p in=[/interface bridge port find where comment=$tag] do={
        :local name [/interface bridge port get $p interface]
        :local permitted false
        :foreach a in=$allowed do={:if ($a=$name) do={:set permitted true}}
        :if (!$permitted || [/interface bridge port get $p bridge]!=$bridge) do={:error "port cleanup ownership mismatch"}
        /interface bridge port remove $p
    }
    :foreach v in=[/interface bridge vlan find where comment=$tag] do={
        :local ids [/interface bridge vlan get $v vlan-ids]
        :if ([:len $ids]!=1 || [:tonum [:pick $ids 0]]<$first || [:tonum [:pick $ids 0]]>$last || [/interface bridge vlan get $v bridge]!=$bridge) do={:error "VLAN cleanup ownership mismatch"}
        /interface bridge vlan remove $v
    }
    :local saved ($state->"uplink")
    :if ([:typeof $saved]="array") do={
        :local p [/interface bridge port find where interface=$trunk]
        :if ([:len $p]!=1 || [/interface bridge port get $p bridge]!=$bridge || [/interface bridge port get $p pvid]!=($saved->"pvid") || [/interface bridge port get $p ingress-filtering]!=($saved->"ingress") || [/interface ethernet get $trunk mac-address]!=($saved->"mac")) do={:error "uplink changed concurrently"}
        :local current [/interface bridge port get $p frame-types]
        :if ($current!=($saved->"frames")) do={
            :if ($current!="admit-all") do={:error "uplink frame policy changed concurrently"}
            :local now [$membership bridge=$bridge port=$trunk]
            :if ($now!=($saved->"membership")) do={:error "uplink VLAN membership changed concurrently"}
            /interface bridge port set $p frame-types=($saved->"frames")
        }
    }
    /tool netwatch set $timer comment="{\"token\":\"\"}"
    :return true
}
