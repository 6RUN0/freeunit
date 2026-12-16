//! The generated client must distinguish an omitted policy from explicit bytes.

use serde_json::{from_value, json, to_value};
use unit_openapi::models::config_settings_http::{ConfigSettingsHttp, RouteRegexInvalidUtf8};

#[test]
fn omitted_policy_stays_absent() {
    let settings = ConfigSettingsHttp::new();
    assert!(to_value(settings).unwrap().get("route_regex_invalid_utf8").is_none());
    let decoded: ConfigSettingsHttp = from_value(json!({})).unwrap();
    assert_eq!(decoded.route_regex_invalid_utf8, None);
}

#[test]
fn explicit_policies_round_trip() {
    use RouteRegexInvalidUtf8::{Bytes, Reject};

    assert_eq!(RouteRegexInvalidUtf8::default(), Bytes);
    for (policy, name) in [(Bytes, "bytes"), (Reject, "reject")] {
        let mut settings = ConfigSettingsHttp::new();
        settings.route_regex_invalid_utf8 = Some(policy);
        let value = to_value(settings).unwrap();
        assert_eq!(value["route_regex_invalid_utf8"], name);
        let decoded: ConfigSettingsHttp = from_value(value).unwrap();
        assert_eq!(decoded.route_regex_invalid_utf8, Some(policy));
    }
}

#[test]
fn both_apis_use_the_policy_endpoint() {
    for source in [
        include_str!("../src/apis/config_api.rs"),
        include_str!("../src/apis/settings_api.rs"),
    ] {
        for (operation, method) in [("get", "GET"), ("update", "PUT"), ("delete", "DELETE")] {
            let name = format!("fn {operation}_settings_route_regex_invalid_utf8(");
            let (_, implementation) = source.rsplit_once(&name).expect("missing policy operation");
            let body = implementation.split_once("\n    }").expect("missing operation body").0;
            assert!(body.contains(&format!("hyper::Method::{method}")));
            assert!(body.contains("\"/config/settings/http/route_regex_invalid_utf8\""));
        }
    }
}
