/* =========================================
   FIXNEAR ISSUE LOCATION MAP
   ========================================= */

document.addEventListener("DOMContentLoaded", function () {

    const mapElement = document.getElementById("issue-map");

    // Only run this code on the report page
    if (!mapElement) {
        return;
    }

    // Default location: Gangavathi area
    const defaultLatitude = 15.4320;
    const defaultLongitude = 75.6380;

    // Create map
    const map = L.map("issue-map").setView(
        [defaultLatitude, defaultLongitude],
        14
    );

    // OpenStreetMap tiles
    L.tileLayer(
        "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
        {
            maxZoom: 19,
            attribution: '&copy; OpenStreetMap contributors'
        }
    ).addTo(map);

    let marker = null;

    // Click anywhere on map
    map.on("click", async function (event) {

        const latitude = event.latlng.lat;
        const longitude = event.latlng.lng;

        // Put marker on selected location
        if (marker) {
            marker.setLatLng([latitude, longitude]);
        } else {
            marker = L.marker([latitude, longitude]).addTo(map);
        }

        marker.bindPopup("📍 Selected location").openPopup();

        // Fill latitude
        document.getElementById("latitude").value =
            latitude.toFixed(6);

        // Fill longitude
        document.getElementById("longitude").value =
            longitude.toFixed(6);

        // Show loading text
        document.getElementById("location_name").value =
            "Finding location...";

        try {

            // Reverse geocoding
            const response = await fetch(
                `https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${latitude}&lon=${longitude}`
            );

            if (!response.ok) {
                throw new Error("Location lookup failed");
            }

            const data = await response.json();

            let locationName = data.display_name;

            if (!locationName) {
                locationName = "Selected map location";
            }

            // Put location name into input
            document.getElementById("location_name").value =
                locationName;

            // Update marker popup
            marker
                .bindPopup(
                    "📍 " + locationName
                )
                .openPopup();

        } catch (error) {

            console.error("Reverse geocoding error:", error);

            document.getElementById("location_name").value =
                "Selected map location";
        }

    });

});