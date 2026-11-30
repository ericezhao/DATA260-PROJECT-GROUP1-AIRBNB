const photo = (index, alt) => ({ url: `/booking-demo/stillwater-${index}.jpg`, alt })

export function previewProperty() {
  return {
    title: 'The Stillwater', property_type: 'Coastal retreat',
    address: { city: 'Big Sur', state: 'California' },
    description: 'Above the Pacific, glass walls and warm timber frame a coastline that changes with the light. Take coffee on the terrace, open the doors to the ocean air, and end the day with a quiet sunset over the water.',
    host: { name: 'Cameron' }, capacity: 4, bedrooms: 2, bathrooms: 2, rating: '4.98', review_count: 24,
    nightly_price: '285.00', cleaning_fee: '75.00', currency: 'USD', status: 'active',
    amenities: ['Ocean view', 'Private terrace', 'Full kitchen', 'Wi-Fi', 'Free parking', 'Indoor fireplace'],
    photos: [
      photo(1, 'Modern coastal home on a bluff at sunset'), photo(2, 'Timber living room overlooking the ocean'),
      photo(3, 'Ocean view from the terrace'), photo(4, 'Sunlit bedroom with an ocean view'),
      photo(5, 'Pool terrace overlooking the Pacific'),
    ],
  }
}
