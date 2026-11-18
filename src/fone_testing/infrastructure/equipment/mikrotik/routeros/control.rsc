# Installed by an administrator, policy=read,write,test,
# dont-require-permissions=yes. CI itself has only ssh,read.
# No :parse, :execute, user-supplied source, menu path, or property name.
:global foWifiRequest
:local q [:deserialize from=json value=$foWifiRequest options=json.no-string-conversion]
:set foWifiRequest
:local nonce ($q->"request")
:local stage "request-validation"
:local fail do={
    :put ("FO_WIFI " . [:serialize to=json value={ok=false;request=$nonce;error=$message} options=json.no-string-conversion])
}
:do {
    :if ([:typeof $q] != "array" || [:len $q] > 12) do={:error "invalid request"}
    :local token ($q->"token")
    :if ([:typeof $token] != "str" || [:len $token] != 32 || !($token ~ "^[0-9a-f]+\$")) do={:error "invalid token"}
    :if ([:typeof $nonce] != "str" || [:len $nonce] != 32 || !($nonce ~ "^[0-9a-f]+\$")) do={:error "invalid nonce"}
    :if ([/system script job print count-only where script="fo-wifi-control"] > 1) do={:error "concurrent request"}
    :if ([/system script job print count-only where script="fo-wifi-gc"] > 0) do={:error "watchdog cleanup in progress"}
    :local op ($q->"operation")
    :if (!($op="acquire" || $op="renew" || $op="release" || $op="create" || $op="update" || $op="remove" || $op="status" || $op="station-connect" || $op="station-status" || $op="station-ping" || $op="station-exchange" || $op="ap-exchange")) do={:error "unknown operation"}
    :set stage "watchdog-validation"
    :local timer [/tool netwatch find where name="fo-wifi-watchdog"]
    :if ([:len $timer] != 1 || [/tool netwatch get $timer disabled]) do={:error "watchdog unavailable"}
    :if ([:tostr [/tool netwatch get $timer host]]!="127.0.0.1" || [/tool netwatch get $timer type]!="simple" || [/tool netwatch get $timer interval]>15s || [/tool netwatch get $timer startup-delay]>15s || [/tool netwatch get $timer test-script]!="/system script run fo-wifi-gc use-script-permissions") do={:error "watchdog configuration mismatch"}
    :if ([/system script get fo-wifi-gc invalid] || [/tool netwatch get $timer done-tests]<1) do={:error "watchdog not started"}
    :local state [:deserialize from=json value=[/tool netwatch get $timer comment] options=json.no-string-conversion]
    :local now [:tonum [:timestamp]]
    :local uptime [:tonum [/system resource get uptime]]
    :local owner ($state->"token")
    :local prefix ("fo-wifi-" . [:pick $token 0 8] . "-")
    :local tag ("fo-system-testing/wifi/" . $token)
    :local staName ("fo-sta-" . [:pick $token 0 8])
    :local vrfName ("fo-vrf-" . [:pick $token 0 8])
    :local staTag ("fo-system-testing/station/" . $token)
    :local apxTag ("fo-system-testing/ap-exchange/" . $token)
    :local result [:toarray ""]
    :set stage "lease"
    :if ($op="acquire") do={
        :if ([:len $owner] > 0) do={:error "router already leased; wait for watchdog"}
        :local ttl ($q->"ttl")
        :if ([:typeof $ttl] != "num" || $ttl < 30 || $ttl > 900) do={:error "invalid TTL"}
        /tool netwatch set $timer comment=[:serialize to=json value={token=$token;expires=($now+$ttl);uptime=$uptime;until=($uptime+$ttl)} options=json.no-string-conversion]
        :set result {gateway="172.31.250.1";subnet="172.31.250.0/24";schema=1;station=true;"ap_exchange"=true;fetch=[/system device-mode get fetch]}
    } else={
        # Release is idempotent after a lost acquire/release response or expiry.
        :if ($op="release" && [:len $owner]=0) do={
            :set result {released=true}
        } else={
            :if ($owner != $token) do={:error "lease belongs to another owner"}
            :if ($op!="release" && (($state->"expires") <= $now || ($state->"uptime") > $uptime || ($state->"until") <= $uptime)) do={:error "lease expired"}
            :if ($op="renew") do={
                :local ttl ($q->"ttl")
                :if ([:typeof $ttl] != "num" || $ttl < 30 || $ttl > 900) do={:error "invalid TTL"}
                /tool netwatch set $timer comment=[:serialize to=json value={token=$token;expires=($now+$ttl);uptime=$uptime;until=($uptime+$ttl)} options=json.no-string-conversion]
                :set result {renewed=true}
            }
            :if ($op="create" || $op="update" || $op="station-connect") do={
                :set stage "ap-settings-validation"
                :local ssid ($q->"ssid")
                :local security ($q->"security")
                :local passphrase ($q->"passphrase")
                :local band ($q->"band")
                :set stage "ssid-validation"
                :if ([:typeof $ssid]!="str" || [:len $ssid]<1 || [:len $ssid]>32 || [:typeof [:find $ssid "\00"]]!="nil") do={:error "invalid SSID"}
                :set stage "flag-validation"
                :if ($op!="station-connect" && ([:typeof ($q->"hidden")]!="bool" || [:typeof ($q->"enabled")]!="bool")) do={:error "invalid flags"}
                :set stage "passphrase-type"
                :if ([:typeof $passphrase]!="str") do={:error "invalid passphrase"}
                :set stage "security-mode"
                :if (!($security="open" || $security="owe" || $security="wpa2" || $security="wpa3" || $security="wpa2-wpa3")) do={:error "invalid security"}
                :set stage "passphrase-validation"
                :if ($security="open" || $security="owe") do={
                    :if ([:len $passphrase]>0) do={:error "unexpected passphrase"}
                } else={
                    :if ([:len $passphrase]<8 || [:len $passphrase]>63 || !($passphrase ~ "^[ -~]+\$")) do={:error "invalid passphrase"}
                }
                :local apMaster ""
                :set stage "band-selection"
                :if ($band="2ghz") do={:set apMaster "wifi2"}
                :if ($band="5ghz") do={:set apMaster "wifi1"}
                :if ([:len $apMaster]=0) do={:error "invalid band"}
                :local radio [/interface wifi find where name=$apMaster]
                :set stage "radio-availability"
                :if ([:len $radio]!=1 || ![/interface wifi get $radio master] || [/interface wifi get $radio disabled]) do={:error "physical radio unavailable"}
                :local apId ""
                :set stage "ap-identity"
                :local apName ($q->"name")
                :if ($op="create") do={
                    :set stage "ap-name-collision"
                    :set apName ($prefix . [:pick $nonce 0 8])
                    :if ([:len [/interface wifi find where name=$apName]]>0) do={:error "AP name collision"}
                }
                :if ($op="update") do={
                    :set apId [/interface wifi find where name=$apName]
                    :if ([:len $apId]!=1 || [:pick $apName 0 [:len $prefix]]!=$prefix || [/interface wifi get $apId comment]!=$tag || [/interface wifi get $apId master]) do={:error "AP ownership mismatch"}
                }
                :local capacity 0
                :set stage "radio-capacity"
                :foreach r in=[/interface wifi radio find] do={
                    :if ([/interface wifi radio get $r interface]=$apMaster) do={:set capacity [/interface wifi radio get $r max-interfaces]}
                }
                :local used (1 + [/interface wifi print count-only where master-interface=$apMaster])
                :local consumesSlot true
                :if ($op="update") do={
                    :if ([/interface wifi get $apId master-interface]=$apMaster) do={:set consumesSlot false}
                }
                :if ($consumesSlot && $used >= $capacity) do={:error "radio interface limit reached"}
                :local auth ""
                :local pmf "disabled"
                :if ($security="wpa2") do={:set auth "wpa2-psk"; :set pmf "allowed"}
                :if ($security="wpa3") do={:set auth "wpa3-psk"; :set pmf "required"}
                :if ($security="wpa2-wpa3") do={:set auth "wpa2-psk,wpa3-psk"; :set pmf "allowed"}
                :if ($security="owe") do={:set auth "owe"; :set pmf "required"}
                :if ($op="station-connect") do={
                    :set stage "station-isolation"
                    :if ([:len [/interface find where name=$staName]]>0 || [:len [/ip vrf find where name=$vrfName]]>0) do={:error "station name collision"}
                    :set apId [/interface wifi add name=$staName comment=$staTag master-interface=$apMaster disabled=yes datapath.bridge=none configuration.mode=station configuration.ssid=$ssid]
                    :set stage "station-security"
                    /interface wifi set $apId security.authentication-types=$auth security.passphrase=$passphrase security.management-protection=$pmf security.encryption=ccmp security.wps=disable configuration.station-roaming=no
                    :set stage "station-vrf"
                    /ip vrf add name=$vrfName interfaces=$staName comment=$staTag place-before=[/ip vrf find where name="main"]
                    # RouterOS publishes the VRF firewall interface asynchronously.
                    :for attempt from=1 to=10 do={
                        :if ([:len [/interface find where name=$vrfName]]=0) do={:delay 100ms}
                    }
                    :if ([:len [/interface find where name=$vrfName]]!=1) do={:error "VRF interface unavailable"}
                    :set stage "station-firewall"
                    /ip firewall filter add chain=input action=drop in-interface=$vrfName comment=$staTag place-before=[:pick [/ip firewall filter find where dynamic=no] 0]
                    /ip firewall filter add chain=input action=accept in-interface=$vrfName connection-state=established,related comment=$staTag place-before=[:pick [/ip firewall filter find where dynamic=no] 0]
                    /ip firewall filter add chain=input action=accept in-interface=$vrfName protocol=udp src-port=67 dst-port=68 comment=$staTag place-before=[:pick [/ip firewall filter find where dynamic=no] 0]
                    /ip firewall filter add chain=forward action=drop in-interface=$vrfName comment=$staTag place-before=[:pick [/ip firewall filter find where dynamic=no] 0]
                    /ip firewall filter add chain=forward action=drop out-interface=$vrfName comment=$staTag place-before=[:pick [/ip firewall filter find where dynamic=no] 0]
                    /ipv6 firewall filter add chain=input action=drop in-interface=$vrfName comment=$staTag place-before=[:pick [/ipv6 firewall filter find where dynamic=no] 0]
                    /ipv6 firewall filter add chain=forward action=drop in-interface=$vrfName comment=$staTag place-before=[:pick [/ipv6 firewall filter find where dynamic=no] 0]
                    /ipv6 firewall filter add chain=forward action=drop out-interface=$vrfName comment=$staTag place-before=[:pick [/ipv6 firewall filter find where dynamic=no] 0]
                    :set stage "station-dhcp"
                    /ip dhcp-client add interface=$staName add-default-route=no use-peer-dns=no use-peer-ntp=no disabled=no comment=$staTag
                    :set stage "station-enable"
                    /interface wifi enable $apId
                    :set result {name=$staName}
                } else={
                    :if ($op="create") do={
                        :set stage "ap-create"
                        # Arm ownership/cleanup before enabling any new interface.
                        :set apId [/interface wifi add name=$apName comment=$tag master-interface=$apMaster disabled=yes datapath.bridge=fo-wifi-test datapath.client-isolation=yes configuration.mode=ap configuration.ssid=$ssid]
                    }
                    :set stage "ap-configure"
                    /interface wifi set $apId disabled=yes
                    /interface wifi set $apId master-interface=$apMaster configuration.ssid=$ssid configuration.hide-ssid=($q->"hidden") security.authentication-types=$auth security.passphrase=$passphrase security.management-protection=$pmf security.encryption=ccmp security.wps=disable security.ft=no security.ft-over-ds=no datapath.bridge=fo-wifi-test datapath.client-isolation=yes
                    :set stage "ap-enable"
                    /interface wifi set $apId disabled=(!($q->"enabled"))
                    :set result {name=$apName;bssid=[/interface wifi get $apId mac-address]}
                }
            }
            :if ($op="station-status" || $op="station-ping" || $op="station-exchange") do={
                :set stage "station-status"
                :local sta [/interface wifi find where name=$staName and comment=$staTag and master=no]
                :local lease [/ip dhcp-client find where interface=$staName and comment=$staTag]
                :local vrf [/ip vrf find where name=$vrfName and comment=$staTag]
                :if ([:len $sta]!=1 || [:len $lease]!=1 || [:len $vrf]!=1 || [:len [/interface bridge port find where interface=$staName]]>0) do={:error "station ownership or isolation mismatch"}
                :local bssid ""
                :local peer [/interface wifi registration-table find where interface=$staName and authorized=yes]
                :if ([:len $peer]=1) do={:set bssid [:tostr [/interface wifi registration-table get $peer mac-address]]}
                :local addr ""
                :local server ""
                :if ([/ip dhcp-client get $lease status]="bound") do={
                    :set addr [:tostr [/ip dhcp-client get $lease address]]
                    :set server [:tostr [/ip dhcp-client get $lease dhcp-server]]
                }
                :set result {name=$staName;bssid=$bssid;address=$addr;"dhcp_server"=$server}
                :if ($op!="station-status" && ([:len $bssid]=0 || [:len $server]=0 || [:len $addr]=0)) do={:error "station not ready"}
                :if ($op="station-ping") do={
                    :set stage "station-ping"
                    :local src [:toip [:pick $addr 0 [:find $addr "/"]]]
                    :local replies [/ping address=[:toip $server] vrf=$vrfName src-address=$src count=3 interval=300ms]
                    :set ($result->"replies") $replies
                }
                :if ($op="station-exchange") do={
                    :set stage "station-exchange"
                    :if (![/system device-mode get fetch]) do={:error "Fetch disabled in Device Mode"}
                    :local flow ($q->"nonce")
                    :local port ($q->"port")
                    :if ([:typeof $flow]!="str" || [:len $flow]!=32 || !($flow ~ "^[0-9a-f]+\$") || [:typeof $port]!="num" || $port<1024 || $port>65535) do={:error "invalid exchange"}
                    :local src [:toip [:pick $addr 0 [:find $addr "/"]]]
                    :for idx from=0 to=15 do={
                        :local up ($flow . "u" . $idx . ":")
                        :local down ($flow . "d" . $idx . ":")
                        :for round from=1 to=9 do={:set up ($up . $up); :set down ($down . $down)}
                        :local url ("http://" . $server . ":" . $port . "/" . $flow . "/" . $idx)
                        :set stage "station-fetch"
                        :local response [/tool fetch address=("@" . $vrfName) url=$url src-address=$src http-method=post http-data=[:pick $up 0 16384] http-header-field="Content-Type:application/octet-stream" http-max-redirect-count=0 idle-timeout=2s output=user as-value]
                        :set stage "station-download-validation"
                        :if (($response->"status")!="finished" || ($response->"data")!=[:pick $down 0 16384]) do={:error "station payload mismatch"}
                    }
                    :set stage "station-final-identity"
                    :set peer [/interface wifi registration-table find where interface=$staName and authorized=yes]
                    :if ([:len $peer]!=1 || [:tostr [/interface wifi registration-table get $peer mac-address]]!=$bssid || [:tostr [/ip dhcp-client get $lease address]]!=$addr || [:tostr [/ip dhcp-client get $lease dhcp-server]]!=$server) do={:error "station identity changed"}
                    :set result {status="passed";nonce=$flow;"upload_bytes"=262144;"download_bytes"=262144;bssid=$bssid;"dhcp_server"=$server;address=$addr}
                }
            }
            :if ($op="ap-exchange") do={
                # The router fetches from a station of its own test AP, never from another host.
                :set stage "ap-exchange-validation"
                :if (![/system device-mode get fetch]) do={:error "Fetch disabled in Device Mode"}
                :local flow ($q->"nonce")
                :local port ($q->"port")
                :local target ($q->"address")
                :if ([:typeof $flow]!="str" || [:len $flow]!=32 || !($flow ~ "^[0-9a-f]+\$") || [:typeof $port]!="num" || $port<1024 || $port>65535) do={:error "invalid exchange"}
                :if ([:typeof $target]!="str") do={:error "invalid exchange address"}
                :set stage "ap-exchange-client"
                :local client ""
                :local matches 0
                :foreach leaseId in=[/ip dhcp-server lease find where server="fo-wifi-test" and dynamic] do={
                    :if ([:tostr [/ip dhcp-server lease get $leaseId address]]=$target && [/ip dhcp-server lease get $leaseId status]="bound") do={
                        :set client $leaseId
                        :set matches ($matches + 1)
                    }
                }
                :if ($matches!=1) do={:error "exchange address is not one bound test lease"}
                :set stage "ap-exchange-firewall"
                :if ([:len [/ip firewall filter find where comment=$apxTag]]=0) do={
                    /ip firewall filter add chain=input action=accept in-interface=fo-wifi-test connection-state=established,related comment=$apxTag place-before=[:pick [/ip firewall filter find where dynamic=no] 0]
                }
                :for idx from=0 to=15 do={
                    :local up ($flow . "u" . $idx . ":")
                    :local down ($flow . "d" . $idx . ":")
                    :for round from=1 to=9 do={:set up ($up . $up); :set down ($down . $down)}
                    :local url ("http://" . $target . ":" . $port . "/" . $flow . "/" . $idx)
                    :set stage "ap-exchange-fetch"
                    :local response [/tool fetch url=$url src-address=172.31.250.1 http-method=post http-data=[:pick $up 0 16384] http-header-field="Content-Type:application/octet-stream" http-max-redirect-count=0 idle-timeout=2s output=user as-value]
                    :set stage "ap-exchange-download-validation"
                    :if (($response->"status")!="finished" || ($response->"data")!=[:pick $down 0 16384]) do={:error "access point payload mismatch"}
                }
                :set stage "ap-exchange-final-identity"
                :if ([:tostr [/ip dhcp-server lease get $client address]]!=$target || [/ip dhcp-server lease get $client status]!="bound") do={:error "station lease changed"}
                :set result {status="passed";nonce=$flow;"upload_bytes"=262144;"download_bytes"=262144;address=$target}
            }
            :if ($op="remove" || $op="release") do={
                :set stage "ap-cleanup"
                :foreach apId in=[/interface wifi find where comment=$tag] do={
                    :local apName [/interface wifi get $apId name]
                    :local parent [/interface wifi get $apId master-interface]
                    :if ($op="release" || $apName=($q->"name")) do={
                        :if ([:pick $apName 0 [:len $prefix]]!=$prefix || [/interface wifi get $apId master] || !($parent="wifi1" || $parent="wifi2")) do={:error "AP cleanup ownership mismatch"}
                        /interface wifi remove $apId
                    }
                }
                :if ($op="release") do={
                    :set stage "ap-exchange-cleanup"
                    /ip firewall filter remove [find where comment=$apxTag]
                    :set stage "station-cleanup"
                    :local sta [/interface wifi find where name=$staName and comment=$staTag and master=no]
                    :if ([:len $sta]>0) do={/interface wifi disable $sta}
                    /ip dhcp-client remove [find where interface=$staName and comment=$staTag]
                    /ip firewall filter remove [find where comment=$staTag]
                    /ipv6 firewall filter remove [find where comment=$staTag]
                    /ip vrf remove [find where name=$vrfName and comment=$staTag]
                    :if ([:len $sta]>0) do={/interface wifi remove $sta}
                    /ip dhcp-server lease remove [find where server="fo-wifi-test" and dynamic]
                    /tool netwatch set $timer comment="{\"token\":\"\"}"
                }
                :set result {released=true}
            }
            :if ($op="status") do={
                :local aps [:toarray ""]
                :foreach apId in=[/interface wifi find where comment=$tag] do={
                    :set aps ($aps,{{name=[/interface wifi get $apId name];bssid=[/interface wifi get $apId mac-address];disabled=[/interface wifi get $apId disabled];ssid=[/interface wifi get $apId configuration.ssid]}})
                }
                :set result {aps=$aps;expires=($state->"expires")}
            }
        }
    }
    :put ("FO_WIFI " . [:serialize to=json value={ok=true;request=$nonce;result=$result} options=json.no-string-conversion])
} on-error={
    # RouterOS error strings can echo settings. Return only a fixed message.
    $fail nonce=$nonce message=("operation refused or failed at " . $stage)
}
