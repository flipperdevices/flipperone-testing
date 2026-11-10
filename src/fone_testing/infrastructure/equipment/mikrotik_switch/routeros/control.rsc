:global foVlanRequest
:local q [:deserialize from=json value=$foVlanRequest options=json.no-string-conversion]
:set foVlanRequest
:local nonce ($q->"request")
:local stage "request"
:do {
    :if ([:typeof $q]!="array" || [:len $q]>6) do={:error "invalid request"}
    :local token ($q->"token")
    :if ([:typeof $token]!="str" || [:len $token]!=32 || !($token ~ "^[0-9a-f]+\$") || [:typeof $nonce]!="str" || [:len $nonce]!=32 || !($nonce ~ "^[0-9a-f]+\$")) do={:error "invalid owner/nonce"}
    :if ([/system script job print count-only where script="fo-vlan-control"]>1 || [/system script job print count-only where script="fo-vlan-gc"]>0) do={:error "concurrent operation"}
    :local op ($q->"operation")
    :if (!($op="acquire" || $op="renew" || $op="release" || $op="create" || $op="remove" || $op="status")) do={:error "unknown operation"}
    :set stage "watchdog"
    :local timer [/tool netwatch find where name="fo-vlan-watchdog"]
    :if ([:len $timer]!=1 || [/tool netwatch get $timer disabled] || [/tool netwatch get $timer done-tests]<1 || [/system script get fo-vlan-gc invalid] || [:tostr [/tool netwatch get $timer host]]!="127.0.0.1" || [/tool netwatch get $timer type]!="simple" || [/tool netwatch get $timer interval]>15s || [/tool netwatch get $timer startup-delay]>15s || [/tool netwatch get $timer test-script]!="/system script run fo-vlan-gc use-script-permissions") do={:error "watchdog unavailable"}
    :local state [:deserialize from=json value=[/tool netwatch get $timer comment] options=json.no-string-conversion]
    :local now [:tonum [:timestamp]]
    :local uptime [:tonum [/system resource get uptime]]
    :local owner ($state->"token")
    :local tag ("fo-system-testing/vlan/" . $token)
    :local result [:toarray ""]
    :set stage "lease"
    :if ($op="acquire") do={
        :if ([:len $owner]>0) do={:error "switch already leased"}
        :local ttl ($q->"ttl")
        :if ([:typeof $ttl]!="num" || $ttl<30 || $ttl>900) do={:error "invalid TTL"}
        :if (![/interface bridge get $bridge vlan-filtering]) do={:error "bridge is not VLAN aware"}
        :local p [/interface bridge port find where interface=$trunk]
        :if ([:len $p]!=1 || [/interface bridge port get $p bridge]!=$bridge || [/interface bridge port get $p disabled] || ![/interface bridge port get $p ingress-filtering]) do={:error "uplink unavailable"}
        :local frames [/interface bridge port get $p frame-types]
        :if (!($frames="admit-all" || $frames="admit-only-untagged-and-priority-tagged")) do={:error "unsupported uplink policy"}
        :local saved {pvid=[/interface bridge port get $p pvid];frames=$frames;ingress=[/interface bridge port get $p ingress-filtering];mac=[/interface ethernet get $trunk mac-address];membership=[$membership bridge=$bridge port=$trunk]}
        /tool netwatch set $timer comment=[:serialize to=json value={token=$token;expires=($now+$ttl);uptime=$uptime;until=($uptime+$ttl);uplink=$saved} options=json.no-string-conversion]
        :set result {schema=1;bridge=$bridge;trunk=$trunk;"access_ports"=$allowed;"trunk_ports"=$taggedAllowed;"vlan_min"=$first;"vlan_max"=$last}
    } else={
        :if ($op="release" && [:len $owner]=0) do={
            :set result {restored=true}
        } else={
            :if ($owner!=$token) do={:error "lease belongs to another owner"}
            :if ($op!="release" && (($state->"expires")<=$now || ($state->"uptime")>$uptime || ($state->"until")<=$uptime)) do={:error "lease expired"}
            :if ($op="renew") do={
                :local ttl ($q->"ttl")
                :if ([:typeof $ttl]!="num" || $ttl<30 || $ttl>900) do={:error "invalid TTL"}
                :set ($state->"expires") ($now+$ttl)
                :set ($state->"until") ($uptime+$ttl)
                /tool netwatch set $timer comment=[:serialize to=json value=$state options=json.no-string-conversion]
                :set result {renewed=true}
            }
            :if ($op="create") do={
                :set stage "VLAN-validation"
                :local vid ($q->"vlan_id")
                :local ports ($q->"ports")
                :local tags ($q->"tagged_ports")
                :if ([:typeof $tags]="nil" || [:typeof $tags]="nothing") do={:set tags [:toarray $trunk]}
                :if ([:typeof $tags]!="array" || [:len $tags]<1 || [:len $tags]>[:len $taggedAllowed]) do={:error "invalid tagged ports"}
                :local hasTrunk false
                :local taggedSeen [:toarray ""]
                :foreach name in=$tags do={
                    :local permitted false
                    :foreach t in=$taggedAllowed do={:if ($t=$name) do={:set permitted true}}
                    :foreach prior in=$taggedSeen do={:if ($prior=$name) do={:error "duplicate trunk"}}
                    :set taggedSeen ($taggedSeen,$name)
                    :if (!$permitted) do={:error "trunk not reserved"}
                    :if ($name=$trunk) do={:set hasTrunk true} else={
                        :local peer [/interface bridge port find where interface=$name]
                        :if ([:len $peer]!=1 || [/interface bridge port get $peer bridge]!=$bridge || [/interface bridge port get $peer frame-types]!="admit-all" || [/interface bridge port get $peer disabled]) do={:error "additional trunk changed"}
                    }
                }
                :if (!$hasTrunk || ([:len $ports]=0 && [:len $tags]<2)) do={:error "missing forwarding endpoints"}
                :if ([:typeof $vid]!="num" || $vid<$first || $vid>$last || [:typeof $ports]!="array" || [:len $ports]>[:len $allowed]) do={:error "invalid VLAN/ports"}
                :local seen [:toarray ""]
                :foreach name in=$ports do={
                    :local permitted false
                    :foreach a in=$allowed do={:if ($a=$name) do={:set permitted true}}
                    :foreach prior in=$seen do={:if ($prior=$name) do={:error "duplicate access port"}}
                    :set seen ($seen,$name)
                    :if (!$permitted || [:len [/interface bridge port find where interface=$name]]>0 || [:len [/ip address find where interface=$name]]>0 || [:len [/ip dhcp-client find where interface=$name]]>0 || [/interface ethernet get $name disabled]) do={:error "access port in use or not reserved"}
                }
                :if ([:len [/interface vlan find where vlan-id=$vid]]>0) do={:error "VLAN interface already uses the ID"}
                :foreach v in=[/interface bridge vlan find] do={
                    :foreach item in=[/interface bridge vlan get $v vlan-ids] do={
                        :local text [:tostr $item]
                        :local dash [:find $text "-"]
                        :if ([:typeof $dash]="nil") do={
                            :if ([:tonum $text]=$vid) do={:error "VLAN already exists"}
                        } else={
                            :if ($vid>=[:tonum [:pick $text 0 $dash]] && $vid<=[:tonum [:pick $text ($dash+1) [:len $text]]]) do={:error "VLAN range collision"}
                        }
                    }
                }
                :set stage "uplink-precondition"
                :local uplink [/interface bridge port find where interface=$trunk]
                :local original ($state->"uplink")
                :if ([:len $uplink]!=1 || [/interface bridge port get $uplink bridge]!=$bridge || [/interface bridge port get $uplink pvid]!=($original->"pvid") || [/interface bridge port get $uplink ingress-filtering]!=($original->"ingress")) do={:error "uplink changed concurrently"}
                :local frames [/interface bridge port get $uplink frame-types]
                :if ($frames!=($original->"frames") && $frames!="admit-all") do={:error "uplink frame policy changed concurrently"}
                :if ([$membership bridge=$bridge port=$trunk exclude=$tag]!=($original->"membership")) do={:error "foreign uplink VLAN membership changed"}
                :set stage "VLAN-create"
                /interface bridge vlan add bridge=$bridge vlan-ids=$vid tagged=$tags untagged=$ports comment=$tag
                :foreach name in=$ports do={/interface bridge port add bridge=$bridge interface=$name pvid=$vid ingress-filtering=yes frame-types=admit-only-untagged-and-priority-tagged comment=$tag}
                # Ownership/deadline and original frame policy were saved before this write.
                :set stage "uplink-enable-test-tags"
                :local p [/interface bridge port find where interface=$trunk]
                :local saved ($state->"uplink")
                :if ([/interface bridge port get $p pvid]!=($saved->"pvid") || [/interface bridge port get $p bridge]!=$bridge) do={:error "uplink changed concurrently"}
                /interface bridge port set $p frame-types=admit-all
                :set result {"vlan_id"=$vid;"access_ports"=$ports;"tagged_ports"=$tags;bridge=$bridge}
            }
            :if ($op="remove") do={
                :set stage "VLAN-remove"
                :local vid ($q->"vlan_id")
                :if ([:typeof $vid]!="num" || $vid<$first || $vid>$last) do={:error "invalid VLAN"}
                :foreach p in=[/interface bridge port find where comment=$tag and pvid=$vid] do={/interface bridge port remove $p}
                :foreach v in=[/interface bridge vlan find where comment=$tag] do={:if ([:tostr [/interface bridge vlan get $v vlan-ids]]=[:tostr $vid]) do={/interface bridge vlan remove $v}}
                :set result {removed=true}
            }
            :if ($op="release") do={
                :set stage "restoration"
                :local restored [$cleanup state=$state timer=$timer bridge=$bridge trunk=$trunk allowed=$allowed first=$first last=$last membership=$membership]
                :set result {restored=$restored}
            }
            :if ($op="status") do={
                :local rows [:toarray ""]
                :foreach v in=[/interface bridge vlan find where comment=$tag] do={:set rows ($rows,{{"vlan_ids"=[:tostr [/interface bridge vlan get $v vlan-ids]];tagged=[/interface bridge vlan get $v tagged];untagged=[/interface bridge vlan get $v untagged]}})}
                :set result {vlans=$rows;expires=($state->"expires")}
            }
        }
    }
    :put ("FO_VLAN " . [:serialize to=json value={ok=true;request=$nonce;result=$result} options=json.no-string-conversion])
} on-error={:put ("FO_VLAN " . [:serialize to=json value={ok=false;request=$nonce;error=("operation refused or failed at " . $stage)} options=json.no-string-conversion])}
