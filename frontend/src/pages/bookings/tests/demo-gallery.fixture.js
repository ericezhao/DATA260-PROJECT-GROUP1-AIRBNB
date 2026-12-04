const backgrounds = ['#bf4444', '#2f6a83', '#917c39', '#4a825b', '#785484']

export async function mockDemoGallery(page) {
  await page.route(/\/booking-demo\/stillwater-[1-5]\.jpg$/, async (route) => {
    const filename = new URL(route.request().url()).pathname.split('/').at(-1)
    const index = Number(filename.match(/([1-5])\.jpg$/)[1])
    await route.fulfill({
      contentType: 'image/svg+xml',
      body: `<svg xmlns="http://www.w3.org/2000/svg" width="640" height="400" viewBox="0 0 640 400">
        <rect width="640" height="400" fill="${backgrounds[index - 1]}"/>
        <text x="320" y="225" text-anchor="middle" fill="white" font-size="80">${index}</text>
      </svg>`,
    })
  })
}
