-- listing_details now holds any source's structured record, not only JSON-LD. NULL = fetched, nothing usable.
alter table listing_details rename column json_ld to payload;
