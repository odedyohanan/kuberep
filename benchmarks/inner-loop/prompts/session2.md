Add an optional boolean `spec.shout` to Greeting: when true, the whole message is upper case. Verify
it in a real local cluster: a Greeting with name "Reader" and shout true must produce "HELLO, READER!"
in its ConfigMap, and existing behaviour (including punctuation) must not change.
