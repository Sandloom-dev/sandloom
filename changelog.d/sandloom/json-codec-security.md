### Security

- Replace the unpatched orjson dependency in the kernel and drivers with
  meteorjson, and update the transitive filelock dependency used by developer
  tools. The JSON wire format and public Sandloom APIs remain unchanged.
